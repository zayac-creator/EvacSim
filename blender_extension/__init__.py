# SPDX-License-Identifier: GPL-3.0-or-later

import bpy
import bmesh
import gpu
import json
from copy import copy
from pathlib import Path
from bisect import bisect_right
from heapq import heappop, heappush
from math import atan2, ceil, floor, sin, tau
from time import monotonic
from types import SimpleNamespace
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector

from . import people_flow, site_checks
from .simulation import TRIALS, distances, simulate, fire_history, smoke_sprinklers
from .analysis_results import DEPARTURE_INTERVAL, summarize
from . import building_fire, review, designer, solver, presets, playback, dynamics, publish, fds_motion, risk
from . import engineering,bim,audit,advanced,cad,web_report,glass
from .stair_detection import find_tread_runs, mesh_treads

SCENARIO_MODELS = json.loads(Path(__file__).with_name("scenario_models.json").read_text())


def personal_delay(scene, marker):
    return 0.0 if scene.evacplan_simulation.skip_personal_delay else marker.reaction_delay


def behavior_delay(scene):
    profile = scene.evacplan_simulation.behavior_profile
    group = SCENARIO_MODELS["behavior"]["groups"].get(profile)
    return group["delay"] if group else 0.0


def acoustic_score(index, method="ensemble"):
    acoustic = SCENARIO_MODELS["acoustic"]
    row = acoustic["presets"][int(index)]
    trees = acoustic["ensemble"] if method == "ensemble" else [acoustic["tree"]]
    total = 0
    for node in trees:
        while isinstance(node, list):
            column, threshold, low, high = node
            node = low if row[column] <= threshold else high
        total += node
    return total / len(trees)


MARKERS = {
    "PEOPLE": ("Зона с людьми", "CUBE", (0.15, 0.45, 1.0, 1.0)),
    "EXIT": ("Эвакуационный выход", "CUBE", (0.15, 0.8, 0.25, 1.0)),
    "CANDIDATE": ("Возможный выход", "CUBE", (0.95, 0.65, 0.1, 1.0)),
    "FIRE": ("Очаг пожара", "SPHERE", (1.0, 0.18, 0.1, 1.0)),
    "PERSON": ("Добавить человека", "CUBE", (0.15, 0.45, 1.0, 1.0)),
    "RESERVE": ("Запасной выход", "CUBE", (0.15, 0.75, 0.8, 1.0)),
    "WORKPLACE": ("Рабочее место", "CUBE", (0.4, 0.3, 0.9, 1.0)),
    "EXTINGUISHER": ("Огнетушитель", "CIRCLE", (0.85, 0.15, 0.12, 1.0)),
    "FIRE_HOSE": ("Пожарный кран", "CUBE", (0.75, 0.12, 0.3, 1.0)),
    "SPRINKLER": ("Спринклер", "SPHERE", (0.15, 0.55, 1.0, 1.0)),
    "TECH": ("Технический выход", "CUBE", (0.63, 0.32, 0.9, 1.0)),
    "WINDOW_EXIT": ("Выход через окно", "CUBE", (0.98, 0.55, 0.12, 1.0)),
    "SAFE_ZONE": ("Безопасная зона", "CUBE", (0.26, 0.88, 0.58, 1.0)),
    "STAIR": ("Лестничный маршрут", "CUBE", (0.34, 0.76, 0.92, 1.0)),
    "DETECTOR": ("Датчик дыма", "CIRCLE", (0.95, 0.75, 0.2, 1.0)),
}

ACTIVE_EXIT_KINDS = {"EXIT", "RESERVE"}
FALLBACK_EXIT_KINDS = {"CANDIDATE", "TECH", "WINDOW_EXIT"}
EXIT_KINDS = ACTIVE_EXIT_KINDS | FALLBACK_EXIT_KINDS
PEOPLE_KINDS = {"PEOPLE", "PERSON", "WORKPLACE"}
EQUIPMENT_KINDS = {"EXTINGUISHER", "FIRE_HOSE", "SPRINKLER"}
CUBE_VERTICES = tuple(Vector(point) for point in (
    (-0.5, -0.5, -0.5), (0.5, -0.5, -0.5),
    (0.5, 0.5, -0.5), (-0.5, 0.5, -0.5),
    (-0.5, -0.5, 0.5), (0.5, -0.5, 0.5),
    (0.5, 0.5, 0.5), (-0.5, 0.5, 0.5),
))
CUBE_TRIANGLES = (
    (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
    (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
    (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7),
)
_exit_draw_handler = None
_simulations = {}
_walkthroughs = {}
_paused_elapsed = {}
_walking_objects = {}
_rescue_events = {}
_fire_inputs = {}
_live_fires = {}
_building_fires = {}
_detected_stair_count = {}
_walk_summaries = {}
_exit_comparisons = {}
_equipment_checks = {}
_manual_actions = {}
_picked_equipment = {}
FACE_COLOR = (0.035, 0.04, 0.055, 1.0)
HIDDEN_WALLS = "EvacSim · Невидимые стены"


def meters_per_unit(scene):
    return scene.unit_settings.scale_length if scene.unit_settings.system != "NONE" else 1.0


def get_exit_width(marker):
    return abs(marker.id_data.scale.x) * meters_per_unit(bpy.context.scene)


def set_exit_width(marker, width):
    old_scale = marker.id_data.scale.x
    marker.id_data.scale.x = (-1 if old_scale < 0 else 1) * width / meters_per_unit(bpy.context.scene)


def occupant_count(marker):
    if marker.kind == "PERSON":
        return 1
    if marker.kind == "WORKPLACE":
        return min(marker.occupants, marker.workplace_capacity)
    return marker.occupants


def get_person_height(marker):
    return abs(marker.id_data.scale.z) * meters_per_unit(bpy.context.scene)


def set_person_height(marker, height):
    obj = marker.id_data
    new_scale = height / meters_per_unit(bpy.context.scene)
    if obj.scale.z:
        obj.scale *= new_scale / abs(obj.scale.z)
    else:
        obj.scale = (new_scale,) * 3


def person_mesh():
    # The origin is at the feet and the unscaled figure is one unit tall.
    outline = (
        (-0.09, 0.0), (-0.025, 0.0), (-0.025, 0.36), (0.025, 0.36),
        (0.025, 0.0), (0.09, 0.0), (0.09, 0.48), (0.15, 0.4),
        (0.19, 0.45), (0.15, 0.72), (0.06, 0.76), (0.06, 0.81),
        (0.085, 0.88), (0.055, 1.0), (-0.055, 1.0), (-0.085, 0.88),
        (-0.06, 0.81), (-0.06, 0.76), (-0.15, 0.72), (-0.19, 0.45),
        (-0.15, 0.4), (-0.09, 0.48),
    )
    vertices = [(x, y, z) for y in (-0.055, 0.055) for x, z in outline]
    size = len(outline)
    faces = [tuple(range(size)), tuple(reversed(range(size, 2 * size)))]
    for index in range(size):
        following = (index + 1) % size
        faces.append((following, index, index + size, following + size))
    # Negative local Y is the front. Two raised eyes and a nose show direction.
    body_face_count = len(faces)
    for x in (-0.032, 0.032):
        start = len(vertices)
        vertices.extend((x + v.x * 0.027, -0.057 + v.y * 0.018, 0.927 + v.z * 0.025)
                        for v in CUBE_VERTICES)
        faces.extend(tuple(start + index for index in triangle) for triangle in CUBE_TRIANGLES)
    tip = len(vertices)
    vertices.extend(((-0.016, -0.055, 0.91), (0.016, -0.055, 0.91),
                     (0, -0.055, 0.872), (0, -0.081, 0.887)))
    faces.extend(((tip, tip + 3, tip + 1), (tip + 1, tip + 3, tip + 2),
                  (tip + 2, tip + 3, tip)))
    mesh = bpy.data.meshes.new("EvacSim · Человек")
    mesh.from_pydata(vertices, [], faces)
    body = bpy.data.materials.get("EvacSim · Фигурка") or bpy.data.materials.new("EvacSim · Фигурка")
    body.diffuse_color = MARKERS["PERSON"][2]
    eyes = bpy.data.materials.get("EvacSim · Глаза") or bpy.data.materials.new("EvacSim · Глаза")
    eyes.diffuse_color = FACE_COLOR
    mesh.materials.append(body)
    mesh.materials.append(eyes)
    for polygon in list(mesh.polygons)[body_face_count:-3]:
        polygon.material_index = 1
    mesh.update()
    return mesh


def equipment_mesh(kind):
    mesh = bpy.data.meshes.new(MARKERS[kind][0])
    geometry = bmesh.new()

    def part(center, size, material, cylinder=False):
        transform = Matrix.Translation(center) @ Matrix.Diagonal((*size, 1))
        if cylinder:
            result = bmesh.ops.create_cone(
                geometry, cap_ends=True, cap_tris=False, segments=16,
                radius1=0.5, radius2=0.5, depth=1, matrix=transform,
            )
        else:
            result = bmesh.ops.create_cube(geometry, size=1, matrix=transform)
        for vertex in result["verts"]:
            for face in vertex.link_faces:
                face.material_index = material

    if kind == "EXTINGUISHER":
        part((0, 0, 0.21), (0.16, 0.16, 0.42), 0, True)
        part((0, 0, 0.44), (0.08, 0.08, 0.07), 1, True)
        part((0.025, 0, 0.49), (0.17, 0.04, 0.035), 1)
        part((0, -0.079, 0.23), (0.08, 0.012, 0.12), 2)
    elif kind == "FIRE_HOSE":
        part((0, 0, 0), (0.48, 0.17, 0.54), 0)
        part((0, -0.087, 0.02), (0.33, 0.018, 0.29), 2)
        part((0.13, -0.106, -0.12), (0.065, 0.026, 0.03), 1)
    else:
        part((0, 0, -0.07), (0.055, 0.055, 0.14), 2, True)
        part((0, 0, -0.015), (0.13, 0.13, 0.035), 1, True)
        part((0, 0, -0.15), (0.025, 0.025, 0.10), 0, True)
        part((0, 0, -0.20), (0.13, 0.13, 0.025), 2, True)
    geometry.to_mesh(mesh)
    geometry.free()
    for name, color in (
        ("Красный", (0.84, 0.04, 0.035, 1)),
        ("Графит", (0.05, 0.06, 0.07, 1)),
        ("Светлый", (0.84, 0.87, 0.91, 1)),
    ):
        name = "EvacSim · " + name
        material = bpy.data.materials.get(name) or bpy.data.materials.new(name)
        material.diffuse_color = color
        mesh.materials.append(material)
    return mesh


def hits_building(scene, depsgraph, origin, direction, distance, unit):
    hidden_walls = scene.evacplan_simulation.hidden_walls
    if hidden_walls is not None:
        for wall in hidden_walls.objects:
            if not wall.evacplan_marker.invisible_wall:
                continue
            inverse = wall.matrix_world.inverted_safe()
            local_ray = inverse.to_3x3() @ (direction * distance)
            if local_ray.length and wall.ray_cast(
                inverse @ origin, local_ray.normalized(), distance=local_ray.length, depsgraph=depsgraph,
            )[0]:
                return True
    epsilon = 0.001 / unit
    while distance > 0:
        hit, location, _, _, obj, _ = scene.ray_cast(depsgraph, origin, direction, distance=distance)
        if not hit:
            return False
        marker = obj.original.evacplan_marker
        if marker.kind not in {"PERSON", *EQUIPMENT_KINDS} and not (marker.opening=="DOOR" and (marker.is_open or marker.auto_door)):
            return True
        advance = (location - origin).length + epsilon
        origin += direction * advance
        distance -= advance
    return False


@persistent
def upgrade_markers(_filepath):
    updated_person = None
    for scene in bpy.data.scenes:
        for obj in scene.objects:
            if obj.library is not None:
                continue
            marker = obj.evacplan_marker
            if obj.type == "EMPTY" and obj.empty_display_type == "ARROWS" and marker.kind in EXIT_KINDS:
                obj.empty_display_type = "CUBE"
                obj.empty_display_size = 0.5
                obj.scale.x = marker.get("exit_width", 1.0) / meters_per_unit(scene)
            elif marker.kind == "PERSON" and obj.type == "MESH":
                mesh = obj.data
                if (mesh.library is not None or not mesh.name.startswith(("EvacSim · Человек","EvacPlan · Человек"))
                        or len(mesh.vertices) != 44 or len(mesh.polygons) != 24
                        or mesh.materials or mesh.shape_keys):
                    continue
                if updated_person is None:
                    updated_person = person_mesh()
                if all((old.co - new.co).length < 1e-6
                       for old, new in zip(mesh.vertices, updated_person.vertices)):
                    obj.data = updated_person
    if updated_person is not None and not updated_person.users:
        bpy.data.meshes.remove(updated_person)


@persistent
def clear_simulations(_filepath):
    audit.runs.clear()
    solver.jobs.clear()
    designer.results.clear()
    review.devices.clear()
    fds_motion.locations.clear()
    _fire_inputs.clear()
    _simulations.clear()
    stop_all_walkthroughs(None)
    _walk_summaries.clear()
    _exit_comparisons.clear()
    _equipment_checks.clear()
    _manual_actions.clear()
    _picked_equipment.clear()
    _detected_stair_count.clear()


def scenario_grid(context, points, floor_z, unit, cell_size=1.0, connect=True):
    step = cell_size / unit
    padding = ceil(5 / cell_size)
    low_x = floor(min(point.x for point in points) / step) - padding
    high_x = ceil(max(point.x for point in points) / step) + padding
    low_y = floor(min(point.y for point in points) / step) - padding
    high_y = ceil(max(point.y for point in points) / step) + padding
    if (high_x - low_x + 1) * (high_y - low_y + 1) > 10000:
        raise ValueError("Слишком большой участок. Выберите часть одного этажа.")

    scene = context.scene
    depsgraph = context.evaluated_depsgraph_get()
    down = Vector((0, 0, -1))
    positions = {}
    for x in range(low_x, high_x + 1):
        for y in range(low_y, high_y + 1):
            point = Vector(((x + 0.5) * step, (y + 0.5) * step, floor_z))
            hit = hits_building(scene, depsgraph, point - down * (0.15 / unit), down, 0.4 / unit, unit)
            if hit:
                positions[x, y] = point

    neighbors = {cell: [] for cell in positions}
    if not connect:
        return positions, neighbors
    for (x, y), point in positions.items():
        for other in ((x + 1, y), (x, y + 1)):
            if other not in positions:
                continue
            if clear_walk_segment(scene, depsgraph, point, positions[other], unit):
                neighbors[x, y].append(other)
                neighbors[other].append((x, y))
    return positions, neighbors


def clear_walk_segment(scene, depsgraph, start, end, unit, heights=(0.2, 0.65, 1.25)):
    delta = end - start
    if delta.length < 1e-6:
        return True
    return not any(
        hits_building(scene, depsgraph, start + Vector((0, 0, height / unit)),
                      delta.normalized(), delta.length, unit)
        for height in heights
    )


def avoids_sources(start, end, sources, radius):
    delta = end - start
    for source in sources:
        fraction = (source - start).dot(delta) / delta.length_squared if delta.length_squared else 0
        closest = start.lerp(end, max(0.0, min(1.0, fraction)))
        if (source - closest).length < radius:
            return False
    return True


def closest_exit_routes(positions, neighbors, endpoints):
    costs = {}
    next_stop = {}
    queue = []
    for cell, point in endpoints:
        cost = (positions[cell] - point).length
        if cost < costs.get(cell, float("inf")):
            costs[cell] = cost
            next_stop[cell] = point
            heappush(queue, (cost, cell))
    while queue:
        cost, cell = heappop(queue)
        if cost != costs[cell]:
            continue
        for other in neighbors[cell]:
            candidate = cost + (positions[cell] - positions[other]).length
            if candidate < costs.get(other, float("inf")):
                costs[other] = candidate
                next_stop[other] = cell
                heappush(queue, (candidate, other))
    return costs, next_stop


def smooth_path(path, clear_segment):
    result = [path[0]]
    index = 0
    while index < len(path) - 1:
        following = next(
            candidate for candidate in range(len(path) - 1, index, -1)
            if candidate == index + 1 or clear_segment(path[index], path[candidate])
        )
        result.append(path[following])
        index = following
    return result


def window_exit_path(context, obj, floor_z, unit):
    if abs(floor_z * unit - context.scene.evacplan_simulation.ground_level) > 0.15:
        return None
    sill = obj.matrix_world.translation
    if not 0 <= (sill.z - floor_z) * unit <= 1.4:
        return None
    outside = obj.matrix_world.to_quaternion() @ Vector((0, -1, 0))
    outside.z = 0
    if outside.length < 1e-6:
        return None
    offset = outside.normalized() * (0.75 / unit)
    floor_point = Vector((*sill.xy, floor_z))
    approach, landing = floor_point - offset, floor_point + offset
    raised = sill + Vector((0, 0, 0.10 / unit))
    depsgraph = context.evaluated_depsgraph_get()
    down = Vector((0, 0, -1))
    for point in (approach, landing):
        if not hits_building(context.scene, depsgraph, point - down * (0.15 / unit), down, 0.4 / unit, unit):
            return None
    for height in (0.0, 0.65):
        start = raised - offset + Vector((0, 0, height / unit))
        if hits_building(context.scene, depsgraph, start, offset.normalized(), 2 * offset.length, unit):
            return None
    return approach, raised - offset * 0.52, raised + offset * 0.52, landing


def walk_routes(context, people, exits, floor_z, unit, fire_markers=(), fallback_exits=(), hazard=None,
                safe_zones=()):
    cell_size = 0.5
    all_exits = [
        obj for obj in (*exits, *fallback_exits)
        if obj.evacplan_marker.kind not in EXIT_KINDS or not obj.evacplan_marker.exit_blocked
    ]
    exit_links = {}
    exit_locations = {}
    for obj in all_exits:
        if obj.evacplan_marker.kind == "WINDOW_EXIT":
            path = window_exit_path(context, obj, floor_z, unit)
            if path is None or not avoids_sources(path[0], path[-1], [
                Vector((*source.matrix_world.translation.xy, floor_z)) for source in fire_markers
            ], 1 / unit):
                continue
            if hazard and any(hazard[0].burning(tuple(floor(value * unit) for value in point.xy), hazard[1])
                              for point in path):
                continue
            exit_locations[obj] = path[0]
            exit_links[tuple(path[0])] = list(path[1:])
        elif obj.evacplan_marker.door_portal:
            center = Vector((*obj.matrix_world.translation.xy, floor_z))
            outward = obj.matrix_world.to_quaternion() @ Vector((0, -1, 0))
            outward.z = 0
            if outward.length < 1e-6:
                continue
            offset = outward.normalized() * (0.65 / unit)
            approach = center - offset
            exit_locations[obj] = approach
            exit_links[tuple(approach)] = [center, center + offset]
        else:
            exit_locations[obj] = Vector((*obj.matrix_world.translation.xy, floor_z))
    people_points = [Vector((*obj.matrix_world.translation.xy, floor_z)) for obj in people]
    zone_points = [Vector((*obj.matrix_world.translation.xy, floor_z)) for obj in safe_zones]
    points = people_points + list(exit_locations.values()) + zone_points
    positions, neighbors = scenario_grid(context, points, floor_z, unit, cell_size, connect=False)
    depsgraph = context.evaluated_depsgraph_get()
    sources = [Vector((*obj.matrix_world.translation.xy, floor_z)) for obj in fire_markers]

    def cell_at(point):
        return tuple(floor(value * unit / cell_size) for value in point.xy)

    def usable_segment(start, end):
        if not avoids_sources(start, end, sources, 1.0 / unit):
            return False
        delta = end - start
        samples = max(1, ceil(delta.length * unit / 0.2))
        sample_points = [start.lerp(end, index / samples) for index in range(samples + 1)]
        if any(cell_at(point) not in positions for point in sample_points):
            return False
        if hazard:
            result, second = hazard
            if any(result.burning(tuple(floor(value * unit) for value in point.xy), second)
                   for point in sample_points):
                return False
        if not clear_walk_segment(context.scene, depsgraph, start, end, unit):
            return False
        if delta.length_squared == 0:
            return True
        side = Vector((-delta.y, delta.x, 0)).normalized() * (0.12 / unit)
        return all(clear_walk_segment(context.scene, depsgraph, start + shift, end + shift, unit)
                   for shift in (side, -side))

    def attachments(point):
        x, y = cell_at(point)
        for cell in ((x + dx, y + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
            if cell in positions and usable_segment(point, positions[cell]):
                yield cell

    for (x, y), point in positions.items():
        for other in ((x + 1, y), (x, y + 1), (x + 1, y + 1), (x + 1, y - 1)):
            if other in positions and usable_segment(point, positions[other]):
                neighbors[x, y].append(other)
                neighbors[other].append((x, y))

    def point_group(exit_points):
        costs, next_stop = closest_exit_routes(
            positions, neighbors, ((cell, point) for point in exit_points for cell in attachments(point)),
        )
        return exit_points, costs, next_stop

    def find_path(point, group):
        exit_points, costs, next_stop = group
        direct = min((end for end in exit_points if usable_segment(point, end)),
                     key=lambda end: (point - end).length, default=None)
        cell = min((cell for cell in attachments(point) if cell in costs),
                   key=lambda cell: (point - positions[cell]).length + costs[cell], default=None)
        if cell is None and direct is None:
            return None
        path = [point]
        if cell is not None:
            waypoints = []
            stop = cell
            while isinstance(stop, tuple):
                waypoints.append(positions[stop])
                stop = next_stop[stop]
            for waypoint in (*waypoints, stop):
                if (waypoint - path[-1]).length > 1e-6:
                    path.append(waypoint)
            path = smooth_path(path, usable_segment)
        if direct is not None and (cell is None or (direct - point).length <= sum(
                (end - start).length for start, end in zip(path, path[1:]))):
            path = [point, direct] if (direct - point).length > 1e-6 else [point]
        return path

    zones = point_group(zone_points)
    for obj, approach in list(exit_locations.items()):
        key = tuple(approach)
        link = exit_links.get(key, [])
        if obj.evacplan_marker.door_portal and not all(
            usable_segment(start, end) for start, end in zip([approach, *link], link)
        ):
            del exit_locations[obj]
            continue
        if zone_points:
            to_safety = find_path(link[-1] if link else approach, zones)
            if to_safety is None:
                del exit_locations[obj]
                continue
            exit_links[key] = [*link, *to_safety[1:]]

    primary = point_group([point for obj, point in exit_locations.items() if obj in exits])
    fallback = point_group([point for obj, point in exit_locations.items() if obj in fallback_exits])
    exit_names = {tuple(point): obj.name for obj, point in exit_locations.items()}
    routes = []
    for obj, point in zip(people, people_points):
        path = find_path(point, primary) or find_path(point, fallback)
        if path is None:
            continue
        target = tuple(path[-1])
        path.extend(exit_links.get(target, ()))
        lengths = [0.0]
        for start, end in zip(path, path[1:]):
            lengths.append(lengths[-1] + (end - start).length)
        settings = obj.evacplan_marker
        height = abs(obj.scale.z) if settings.kind == "PERSON" else 1.7 / unit
        delay = personal_delay(context.scene, settings)
        if isinstance(obj, bpy.types.Object):
            delay += behavior_delay(context.scene)
        routes.append((path, lengths, settings.walking_speed / unit, delay,
                       height, obj.name, exit_names[target], occupant_count(settings)))
    return routes


def walking_pose(path, lengths, distance):
    if len(path) == 1:
        return path[0], 0.0
    segment = min(bisect_right(lengths, distance) - 1, len(path) - 2)
    direction = path[segment + 1] - path[segment]
    fraction = (distance - lengths[segment]) / (lengths[segment + 1] - lengths[segment])
    return path[segment].lerp(path[segment + 1], fraction), atan2(direction.x, -direction.y)


def route_pose(route, elapsed, index=0):
    path, lengths, speed, delay, _, _, _, _ = route
    walking_time = elapsed - delay - index * DEPARTURE_INTERVAL
    distance = min(max(0.0, walking_time) * speed, lengths[-1])
    point, angle = walking_pose(path, lengths, distance)
    return point, angle, walking_time, distance


def preview_elapsed(key):
    if key in _paused_elapsed:
        return _paused_elapsed[key]
    started, _, _, duration = _walkthroughs[key]
    return min(duration, max(0.0, monotonic() - started)*playback.rates.get(key,1))


def tool_history(event):
    """Newest pickup first, including equipment already left along the route."""
    while event:
        yield event
        event = event.get("previous")


def tool_at(event, elapsed):
    while event and event.get("previous") and elapsed < event["previous"]["drop"]:
        event = event["previous"]
    return event


def draw_walkthrough(shader, preview, movers, elapsed, events):
    _, routes, triangles, _ = preview
    key = bpy.context.scene.as_pointer()
    vertices = [[], []]
    for route in routes:
        path, lengths, _, _, height, actor_name, _, count = route
        point, _, _, distance = route_pose(route, elapsed)
        event = tool_at(events.get(actor_name), elapsed)
        if bpy.context.scene.evacplan_simulation.planned and len(path)>1:
            shader.bind()
            shader.uniform_float("color",(.96,.77,.13,.72))
            batch_for_shader(shader,"LINE_STRIP",{"pos":[p+Vector((0,0,.03*height)) for p in path]}).draw(shader)
        if event:
            playback.stream(shader,event,point,height,elapsed)
        if event and event.get("hose") and elapsed >= event["pickup"]:
            release = event.get("release", event["finish"])
            tip, _, _, stop = route_pose(route, min(elapsed, release))
            start, _, _, first = route_pose(route, event["pickup"])
            hose = [event["origin"], start]
            hose.extend(path[bisect_right(lengths, first):bisect_right(lengths, stop)])
            hose.append(tip)
            shader.bind()
            shader.uniform_float("color", (1.0, 0.52, 0.03, 1.0))
            for offset in (-0.009, 0, 0.009):
                lift = Vector((offset, offset, 0.045)) * height
                batch_for_shader(shader, "LINE_STRIP", {"pos": [p + lift for p in hose]}).draw(shader)
        if distance > 0 and bpy.context.scene.evacplan_simulation.layer != "FLOW":
            end = bisect_right(lengths, distance)
            trail = list(path[:end])
            if distance < lengths[-1]:
                trail.append(point)
            lift = Vector((0, 0, 0.015 * height))
            shader.bind()
            shader.uniform_float("color", (0.12, 0.9, 0.84, 1.0))
            batch_for_shader(shader, "LINE_STRIP", {"pos": [p + lift for p in trail]}).draw(shader)
        if actor_name in movers:
            continue
        for index in range(count):
            point, angle, walking_time, distance = route_pose(route, elapsed, index)
            rotation = Matrix.Rotation(angle, 3, "Z")
            if (playback.blend_for(key,actor_name,elapsed)[1:] != (0,1.)
                    or playback.carry_for(key,actor_name,elapsed)):
                posed = playback.posed_vertices(key,route,elapsed,event)
                world = [point+rotation@(p*height) for p in posed]
                for n in range(0,len(world),8):
                    target = vertices[int(n//8 in (4,9,12,13))]
                    for a,b,c,d in playback.FACES:
                        target.extend(world[n+i] for i in (a,b,c,a,c,d))
                continue
            swing = 0.23 * sin(tau * walking_time) if 0 < distance < lengths[-1] else 0.0
            for target, source in zip(vertices, triangles):
                for vertex in source:
                    displacement = swing * max(0.0, 0.36 - vertex.z)
                    stride = Vector((vertex.x, vertex.y + (displacement if vertex.x >= 0 else -displacement), vertex.z))
                    target.append(point + rotation @ (stride * height))
    for positions, color in zip(vertices, (MARKERS["PERSON"][2], FACE_COLOR)):
        if positions:
            shader.bind()
            shader.uniform_float("color", color)
            batch_for_shader(shader, "TRIS", {"pos": positions}).draw(shader)


def reset_walkthrough(key):
    advanced.restore(key)
    playback.reset(key)
    review.door_times.pop(key, None)
    _paused_elapsed.pop(key, None)
    _building_fires.pop(key, None)
    _live_fires.pop(key, None)
    _rescue_events.pop(key, None)
    _walkthroughs.pop(key, None)
    for obj, matrix, _ in _walking_objects.pop(key, {}).values():
        try:
            obj.matrix_basis = matrix
        except ReferenceError:
            continue


@persistent
def stop_all_walkthroughs(_context):
    for key in tuple(_walkthroughs):
        reset_walkthrough(key)
        _walk_summaries.pop(key, None)


def reset_scene_preview(context):
    key = context.scene.as_pointer()
    if key in _walkthroughs:
        reset_walkthrough(key)
        _walk_summaries.pop(key, None)
        context.view_layer.update()


def move_walkthrough_people(key, now):
    started, routes, _, _ = _walkthroughs[key]
    advanced.animate(key,now-started)
    playback.camera(key,_walkthroughs[key],now-started)
    movers = _walking_objects.get(key, {})
    for route in routes:
        for event in tool_history(_rescue_events.get(key, {}).get(route[-3])):
            if event.get("hose"):
                continue
            tool, original, scale = movers[event["tool"]]
            if now - started < event["pickup"]:
                tool.matrix_basis = original
                continue
            drop = event.get("drop", float("inf"))
            point, angle, _, _ = route_pose(route, min(now - started, drop))
            for (begin,end),target in zip(event.get("actions",()),event.get("targets",())):
                if begin<=now-started<end:
                    angle = atan2(target.x-point.x,point.y-target.y)
            rotation = Matrix.Rotation(angle, 4, "Z").to_quaternion()
            prev,mode,f = playback.blend_for(key,route[-3],now-started)
            grip = (.24,.24,.04,0.)
            z = 0 if now-started >= drop else grip[prev]*(1-f)+grip[mode]*f
            hand = rotation @ Vector((0.15, -.17, z)) * route[4]
            tool.matrix_world = Matrix.LocRotScale(point + hand, rotation, scale)
        mover = movers.get(route[-3])
        if mover is None:
            continue
        obj, original, scale = mover
        try:
            if obj.mode != "OBJECT":
                continue
            active = tool_at(_rescue_events.get(key,{}).get(route[-3]),now-started)
            playback.animate(key,obj,route,now-started,active)
            if now - started <= route[3]:
                obj.matrix_basis = original
                continue
            point, angle, _, _ = route_pose(route, now - started)
            if active:
                for (begin,end),target in zip(active.get("actions",()),active.get("targets",())):
                    if begin<=now-started<end:
                        angle = atan2(target.x-point.x,point.y-target.y)
            rotation = Matrix.Rotation(angle, 4, "Z").to_quaternion()
            obj.matrix_world = Matrix.LocRotScale(point, rotation, scale)
        except ReferenceError:
            continue


def redraw_walkthrough():
    now = monotonic()
    for key in tuple(_walkthroughs):
        if key not in _paused_elapsed:
            started,_,_,duration = _walkthroughs[key]
            move_walkthrough_people(key, started+min(duration,(now-started)*playback.rates.get(key,1)))
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()
    for key, (started, _, _, duration) in _walkthroughs.items():
        if key not in _paused_elapsed and now < started + duration/playback.rates.get(key,1):
            return 1 / 30
    return None


def draw_map(shader, values, unit, settings, crowd, cell_size=1.):
    layers = [[], [], []]
    for (x,y,z), value in values.items():
        if not review.visible(settings,z):
            continue
        index = min(value-1,2) if crowd else (2 if value <= 10 else 1 if value <= 30 else 0)
        layers[index].extend(((x+cell_size*dx)/unit,(y+cell_size*dy)/unit,(z+.075)/unit)
                             for dx,dy in ((.02,.02),(.98,.02),(.98,.98),(.02,.02),(.98,.98),(.02,.98)))
    low = (.08,.43,.98,.32) if settings.layer in {"FDS","CO","CO2","O2"} else (
        (.06,.76,.39,.66) if crowd else (.08,.43,.98,.62))
    for vertices, color in zip(layers, (low,(1,.68,.03,.75),(.98,.08,.04,.8))):
        if vertices:
            shader.bind()
            shader.uniform_float("color",color)
            batch_for_shader(shader,"TRIS",{"pos":vertices}).draw(shader)


def draw_spread(shader, data, second, suppressed=(), cell_size=1, settings=None):
    result, positions, unit = data
    mode = settings.layer if settings else "ALL"
    if mode in {"CO","CO2","O2"}:
        field=getattr(result,"measurements",None)
        if field:
            draw_map(shader,field.gas_cells(positions,unit,second,mode),unit,settings,True,.5)
        return
    if mode == "FDS":
        field = getattr(result,"fds",None)
        if field:
            draw_map(shader,field.map_cells(positions,unit,second),unit,settings,True,.5)
        return
    if mode in {"HEAT","DANGER"}:
        heat = {}
        for cell, t in result.smoke.items():
            if t<=second:
                p = positions[cell]*unit
                k = floor(p.x),floor(p.y),round(p.z,1)
                v=dynamics.heat(result,cell,second)
                if mode=="DANGER":
                    v=max(v,dynamics.obscurity(result,cell,second),float(getattr(result,"debris_time",{}).get(cell,float("inf"))<=second))
                heat[k] = max(heat.get(k,0),v)
        draw_map(shader,{k:40*(1-v) for k,v in heat.items()},unit,settings,False)
        return
    if mode == "ARRIVAL":
        earliest = {}
        for cell, t in result.smoke.items():
            p = positions[cell]*unit
            k = (floor(p.x), floor(p.y), round(p.z,1))
            earliest[k] = min(t,earliest.get(k,t))
        draw_map(shader,earliest,unit,settings,False)
        return
    fire = []
    smoke = []
    light_smoke = []
    half = 0.48 * cell_size / unit
    offsets = tuple(Vector(offset) for offset in (
        (-half, -half, 0.04 / unit), (half, -half, 0.04 / unit),
        (half, half, 0.04 / unit), (-half, half, 0.04 / unit),
    ))
    for cell in positions:
        point = positions[cell]
        if settings and not review.visible(settings,point.z*unit):
            continue
        burning = cell not in suppressed and result.burning(cell,second)
        if mode == "FIRE" and not burning:
            continue
        if burning and mode != "SMOKE":
            layer = fire
        else:
            density = dynamics.obscurity(result,cell,second)
            if density <= .01:
                continue
            layer = light_smoke if density < .5 else smoke
        layer.extend(point + offsets[index] for index in (0, 1, 2, 0, 2, 3))
    water = []
    for cell, activation in result.watered.items():
        if activation <= second and mode == "ALL" and (not settings or review.visible(settings,positions[cell].z*unit)):
            point = positions[cell] + Vector((0, 0, .025 / unit))
            water.extend(point + offsets[index] for index in (0, 1, 2, 0, 2, 3))
    for vertices, color in (
        (light_smoke, (0.55,0.59,0.63,.18)),
        (smoke, (0.34, 0.39, 0.47, 0.46)), (fire, (1.0, 0.22, 0.04, 0.68)),
        (water, (0.03, 0.52, 1.0, 0.46)),
    ):
        if vertices:
            shader.bind()
            shader.uniform_float("color", color)
            batch_for_shader(shader, "TRIS", {"pos": vertices}).draw(shader)


def draw_exit_volumes():
    context = bpy.context
    viewport = context.space_data
    if not viewport.overlay.show_overlays:
        return
    exits = [
        obj for obj in context.visible_objects
        if obj.evacplan_marker.kind in EXIT_KINDS | {"SAFE_ZONE"}
        and obj.visible_get(view_layer=context.view_layer, viewport=viewport)
    ]
    data = _simulations.get(context.scene.as_pointer())
    key = context.scene.as_pointer()
    preview = _walkthroughs.get(key)
    elapsed = preview_elapsed(key) if preview else 0
    if not exits and data is None and preview is None:
        return

    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    depth_test = gpu.state.depth_test_get()
    blend = gpu.state.blend_get()
    gpu.state.depth_test_set("LESS_EQUAL")
    gpu.state.blend_set("ALPHA")
    gpu.state.face_culling_set("BACK")
    try:
        building = _building_fires.get(context.scene.as_pointer())
        settings = context.scene.evacplan_simulation if preview else None
        if preview and settings.layer == "FLOW":
            people_flow.draw(preview[1], elapsed, meters_per_unit(context.scene), settings)
        elif preview and settings.layer == "DENSITY":
            unit = meters_per_unit(context.scene)
            draw_map(shader,review.density(preview[1],elapsed,unit),unit,settings,True)
        elif preview and building:
            history, base = building
            draw_spread(shader, history, base + elapsed, cell_size=.5, settings=settings)
            if settings.volumes and settings.layer in {"ALL","FIRE","SMOKE"}:
                playback.volume(shader,history,base+elapsed,settings,.5)
        elif data is not None:
            suppressed = set()
            if preview:
                for latest in _rescue_events.get(context.scene.as_pointer(), {}).values():
                    for event in tool_history(latest):
                        if elapsed >= event["finish"]:
                            suppressed.update(event["cells"])
            second = context.scene.evacplan_simulation.second
            live = _live_fires.get(context.scene.as_pointer())
            if preview and live:
                second = live[1] + elapsed
                data = (live[0], data[1], data[2])
            draw_spread(shader, data, second, suppressed, settings=settings)
            playback.outdoor_smoke(shader,data[0],second,context.scene.evacplan_simulation,data[2])
        if preview is not None:
            draw_walkthrough(shader, preview, _walking_objects.get(key, {}), elapsed,
                             _rescue_events.get(key, {}))
        for obj in exits:
            vertices = [obj.matrix_world @ point for point in CUBE_VERTICES]
            batch = batch_for_shader(shader, "TRIS", {"pos": vertices}, indices=CUBE_TRIANGLES)
            shader.bind()
            color = (0.95, 0.18, 0.12, 0.4) if obj.evacplan_marker.exit_blocked else (*obj.color[:3], 0.28)
            shader.uniform_float("color", color)
            batch.draw(shader)
        if key in designer.results:
            for obj in context.visible_objects:
                if obj.get("evacplan_preview")=="design":
                    shader.bind()
                    shader.uniform_float("color",(*obj.color[:3],.48))
                    batch_for_shader(shader,"TRIS",{"pos":[obj.matrix_world@p for p in CUBE_VERTICES]},
                                     indices=CUBE_TRIANGLES).draw(shader)
    finally:
        gpu.state.face_culling_set("NONE")
        gpu.state.blend_set(blend)
        gpu.state.depth_test_set(depth_test)


class EvacPlanMarker(PropertyGroup):
    floor_area: EnumProperty(name="Зона пола",items=[
        ("AUTO","Авто","В офисе границы задают объекты «Плита этажа»"),
        ("INDOOR","Помещение","Задать границы этажа по плите"),
        ("OUTDOOR","Улица","Проход без распространения огня по покрытию")])
    team: StringProperty(name="Группа следования")
    auto_door: BoolProperty(name="Открывается при подходе")
    collapse_after: FloatProperty(name="Обрушение после возгорания, с",min=0,default=0,description="0 отключает обрушение")
    role: EnumProperty(name="Группа",items=[("CUSTOM","Свои параметры",""),("STAFF","Сотрудник",""),
        ("VISITOR","Посетитель",""),("LIMITED","Маломобильный",""),("HELPER","Помощник","")])
    stress: FloatProperty(name="Паника",default=0,min=0,max=1,subtype="FACTOR")
    surface: EnumProperty(name="Материал",items=[("DEFAULT","Обычный",""),("WOOD","Дерево",""),
        ("FABRIC","Текстиль",""),("PLASTIC","Пластик",""),("FURNITURE","Мебель",""),("MINERAL","Бетон","")])
    opening: EnumProperty(name="Конструкция",items=[("SOLID","Сплошная",""),("DOOR","Дверь",""),
        ("WINDOW","Окно",""),("VENT","Вентиляция","")])
    is_open: BoolProperty(name="Открыто")
    breakable_glass: BoolProperty(name="Стекло может лопнуть",default=True)
    duct: StringProperty(name="Общий канал")
    flow: FloatProperty(name="Расход, м³/с",default=0.,min=-20,max=20,description="Плюс — вытяжка, минус — приток. Ноль — пассивный проём")
    fan_face: EnumProperty(name="Рабочая грань",items=[(str(i),v,"") for i,v in enumerate(("−X","+X","−Y","+Y","−Z","+Z"))],default="4")
    kind: EnumProperty(
        items=[("NONE", "Без метки", "")]
        + [(key, label, "") for key, (label, _, _) in MARKERS.items()],
        default="NONE",
    )
    occupants: IntProperty(name="Число людей", default=1, min=0)
    workplace_capacity: IntProperty(name="Всего мест", default=1, min=1)
    room_name: StringProperty(name="Помещение")
    equipment_type: StringProperty(name="Тип оборудования")
    equipment_range: FloatProperty(
        name="Зона обслуживания (м)", min=0, default=0,
        description="Сценарная длина пути или радиус для спринклера. Ноль оставляет значение неопределённым",
    )
    extinguisher_charges: IntProperty(
        name="Запас подач", default=3, min=1, max=20,
        description="Число коротких подач за один учебный сценарий",
    )
    hose_length: EnumProperty(
        name="Длина рукава", items=[(str(m), f"{m} м", "") for m in (10, 15, 20)],
        default="15",
    )
    sprinkler_operating: BoolProperty(
        name="Учебный пуск по дыму", default=True,
        description="Включить орошение через 2 секунды после появления дыма под спринклером",
    )
    person_height: FloatProperty(
        name="Рост фигурки (м)", min=0.01, get=get_person_height, set=set_person_height,
    )
    walking_speed: FloatProperty(
        name="Скорость свободной ходьбы (м/с)", default=1.2, min=0.01,
        description="Стартовое значение для учебного сценария",
    )
    reaction_delay: FloatProperty(name="Задержка после оповещения (с)", default=0, min=0)
    exit_width: FloatProperty(
        name="Ширина прохода (м)", min=0.01, get=get_exit_width, set=set_exit_width,
    )
    exit_blocked: BoolProperty(
        name="Заблокирован",
        description="Исключить этот выход при расчёте эвакуации",
        default=False,
    )
    door_portal: BoolProperty(name="В дверном проёме", default=False)
    invisible_wall: BoolProperty(default=False)
    prior_hide_render: BoolProperty(default=False)
    stair_speed: FloatProperty(
        name="Скорость спуска (м/с)", min=0.05, default=0.45,
        description="Скорость в учебной анимации на размеченной лестнице",
    )


def get_playhead(self):
    key = self.id_data.as_pointer()
    if key not in _walkthroughs:
        return 0.0
    return preview_elapsed(key)/max(.001,_walkthroughs[key][3])


def set_playhead(self, value):
    key = self.id_data.as_pointer()
    if key in _walkthroughs:
        started, _, _, duration = _walkthroughs[key]
        _paused_elapsed[key] = value*duration
        move_walkthrough_people(key, started+value*duration)


class EvacPlanSimulationSettings(PropertyGroup):
    flow_tail: FloatProperty(name="След движения, с", default=1.5, min=0, max=5)
    gap_target: FloatProperty(name="Заданное расстояние, м", min=0, precision=3)
    gap_pair: StringProperty(options={"SKIP_SAVE"})
    gap_value: FloatProperty(options={"SKIP_SAVE"})
    site_kind: EnumProperty(name="Объект", items=[
        ("CIVIL","Гражданский · офис","Предварительный расчёт для офиса"),
        ("INDUSTRIAL","Производственный","Учебная оценка по частотам событий")])
    glass_break: BoolProperty(name="Разрушение стёкол от нагрева",default=True)
    glass_temperature: FloatProperty(name="Порог стекла, °C",default=180,min=21,max=1200,precision=0,
        description="Условная температура сценария. У датчиков FDS используется температура газа")
    window_fire: BoolProperty(name="Огонь через окна на этаж выше",default=True,
        description="Учебный перенос между открытыми окнами одного фасада при запуске эвакуации")
    wind_speed: FloatProperty(name="Ветер, м/с",default=2.,min=0.,max=40.,precision=1)
    wind_direction: FloatProperty(name="Куда дует, °",default=0.,min=0.,max=360.,precision=0,
        description="От оси +X против часовой стрелки при виде сверху")
    skip_personal_delay: BoolProperty(name="Без личных задержек старта",
        description="Игнорировать заданные у людей секунды ожидания. Групповые задержки и сигнал сохраняются")
    extended: BoolProperty(name="Плотная толпа и травмы",default=False)
    fatal_factor: FloatProperty(name="Условная гибель · доли порога",min=1.01,default=2.,description="Учебный сценарий, не медицинский прогноз")
    layered: BoolProperty(name="Слои дыма по высоте",default=False)
    outdoor_enabled: BoolProperty(name="Учитывать улицу",default=True,
        description="Остановить распространение огня по уличному покрытию и ограничить дым на улице")
    color_people: BoolProperty(name="Цвет по состоянию",default=True)
    auto_slice: BoolProperty(name="Разрез при слежении")
    planned: BoolProperty(name="Показать весь путь")
    preview_first: BoolProperty(name="Пауза перед стартом")
    add_exit: BoolProperty(name="Добавить рекомендованный выход",default=True)
    widen: BoolProperty(name="Расширить проход",default=False)
    add_devices: BoolProperty(name="Добавить оборудование",default=True)
    shift_wall: BoolProperty(name="Сместить перегородку")
    volumes: BoolProperty(name="Пламя и дым 3D",default=True)
    minimap: BoolProperty(name="Мини-карта",default=True)
    subject: StringProperty(name="Наблюдать")
    play_rate: EnumProperty(name="Скорость",items=[(str(i),f"×{i}","") for i in (1,2,5,10)],
                            update=playback.set_rate,options={"SKIP_SAVE"})
    template: EnumProperty(name="Здание",items=[(k,v[0],"") for k,v in presets.TYPES.items()])
    fds_seconds: FloatProperty(name="Расчёт FDS, с",default=20.,min=.25,max=600.)
    co_yield: FloatProperty(name="Выход CO, кг/кг",default=.01,min=.0001,max=.3,precision=4)
    feedback: BoolProperty(name="Повторить FDS с тушением",default=False)
    reduction: FloatProperty(name="Снижение мощности, %",min=1,max=99,default=50.)
    theta: BoolProperty(name="Короткие пути (Theta*)", default=True,
        description="Диагонали с проверкой ширины прохода, обходом огня, дыма и людей")
    rescue_people: BoolProperty(name="Выносить пострадавших", default=True,
        description="Свободный участник подбирает человека без сознания и несёт в отмеченную безопасную зону")
    rescue_radius: FloatProperty(name="Путь до пострадавшего, м",default=12.,min=1.,max=100.,
        description="Максимальная длина подхода с учётом препятствий")
    smoke_response: BoolProperty(name="Позы и доза дыма", default=True,
        description="Учебная модель пригибания, ползания и потери сознания")
    smoke_load: FloatProperty(name="Без FED, баллов/с",default=1.,min=.01,max=50.,
        description="Учебная шкала при максимальной плотности дыма. При 100 баллах человек теряет сознание")
    fed_limit: FloatProperty(name="Порог FED в сценарии",default=1.,min=.001,max=10.,precision=3,
        description="Учебный порог остановки при наличии ряда FED в FDS")
    crowd_physics: BoolProperty(name="Инерция и дистанция в толпе",default=False)
    risk_visibility: FloatProperty(name="Предел видимости, м",default=20.,min=.1,max=20.,description="Для небольшого помещения укажите его эффективный диаметр по приложению 1")
    risk_area: FloatProperty(name="Проекция человека, м²",default=.1,min=.01,max=2.,precision=3,description="Общее для прогона значение. По умолчанию М0 в летней одежде")
    fds_motion: BoolProperty(name="Маршруты и скорость по FDS",default=True,
                            description="При запуске эвакуации учитывать местные температуру и видимость")
    fds_heat: FloatProperty(name="Температура ≥, °C",default=60.,min=30.,max=200.,precision=1)
    fds_visibility: FloatProperty(name="Видимость ≤, м",default=2.,min=.1,max=10.,precision=1)
    fds_autoplay: BoolProperty(name="Запускать людей после FDS",default=True)
    detailed: BoolProperty(name="Потоки, очереди и материалы",default=True)
    experiments: IntProperty(name="Прогонов на вариант",default=100,min=100,max=3000)
    exit_predictor: EnumProperty(name="Модель выходов", items=[
        ("auto","Авто · по кросс-валидации","Использовать победителя сравнения"),
        ("catboost","CatBoost","Градиентный бустинг"),
        ("ridge","Ridge Regression","Линейная регрессия"),
        ("knn","k-NN","Пять ближайших соседей")],default="auto")
    show_tools: BoolProperty(name="Предложить и оборудование",default=False)
    playhead: FloatProperty(name="Перемотка", min=0, max=1, subtype="FACTOR", get=get_playhead, set=set_playhead,
                            options={"SKIP_SAVE"}, description="Перемотка ставит просмотр на паузу")
    layer: EnumProperty(name="Карта", items=[
        ("ALL","Огонь, дым и вода",""), ("FIRE","Только огонь",""),
        ("SMOKE","Только дым",""), ("ARRIVAL","Время прихода дыма",""),
        ("HEAT","Нагрев · условный",""),("DANGER","Опасность · огонь и дым",""),("DENSITY","Плотность людей",""),
        ("FLOW","Поток людей","Скопления и недавние траектории людей"),
        ("FDS","FDS · проходимость","Влияние температуры и видимости на движение"),
        ("CO","FDS · угарный газ","CO"),("CO2","FDS · углекислый газ","CO₂"),
        ("O2","FDS · кислород","O₂")],
        default="ALL", options={"SKIP_SAVE"})
    slice_enabled: BoolProperty(name="Срез карты по высоте", options={"SKIP_SAVE"})
    slice_z: FloatProperty(name="Высота пола, м", options={"SKIP_SAVE"})
    device_index: IntProperty(name="Датчик", min=1, default=1, options={"SKIP_SAVE"})
    acoustic_method: EnumProperty(name="Модель тушения", items=[
        ("ensemble", "Ансамбль из 15 деревьев", ""),
        ("tree", "Одно дерево решений", "")], default="ensemble")
    behavior_profile: EnumProperty(name="Поведение группы", items=[
        ("MANUAL", "Только заданная задержка", ""),
        ("FirstTimeVisitors", "Впервые в здании", ""),
        ("RegularVisitors", "Постоянные посетители", ""),
        ("Staff", "Персонал", "")], default="MANUAL")
    acoustic_preset: EnumProperty(name="Лабораторный режим", items=[
        (str(i), f"{row[5]:g} Гц · {row[3]:g} дБ · {row[4]:g} м/с", "")
        for i, row in enumerate(SCENARIO_MODELS["acoustic"]["presets"])])
    wait_for_alarm: BoolProperty(name="Начинать движение после сигнала дыма", default=False,
                                 description="В расчёте пожара реакция людей начинается после первого сигнала на этаже")
    second: IntProperty(name="Время (с)", default=0, min=0, soft_max=120)
    person: IntProperty(name="Номер в отчёте", default=1, min=1)
    ground_level: FloatProperty(name="Уровень 1-го этажа (м)", default=0.0)
    hidden_walls: PointerProperty(type=bpy.types.Collection)
    automatic_stairs: BoolProperty(
        name="Находить лестницы по ступеням", default=True,
        description="Искать прямые лестничные марши с повторяющимися ступенями и площадками",
    )


class EVACPLAN_OT_hide_wall(Operator):
    bl_idname = "evacplan.hide_wall"
    bl_label = "Сделать стену невидимой"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return context.mode == "OBJECT" and any(
            obj.type == "MESH" and obj.evacplan_marker.kind == "NONE" for obj in context.selected_objects
        )

    def execute(self, context):
        scene = context.scene
        collection = scene.evacplan_simulation.hidden_walls
        if collection is None:
            collection = bpy.data.collections.new(HIDDEN_WALLS)
            scene.collection.children.link(collection)
            scene.evacplan_simulation.hidden_walls = collection
        for wall in context.selected_objects:
            marker = wall.evacplan_marker
            if wall.type != "MESH" or marker.kind != "NONE" or marker.invisible_wall:
                continue
            collection.objects.link(wall)
            marker.invisible_wall = True
            marker.prior_hide_render = wall.hide_render
            wall.hide_render = True
            for layer in scene.view_layers:
                if wall.name in layer.objects:
                    wall.hide_set(True, view_layer=layer)
        return {"FINISHED"}


class EVACPLAN_OT_show_walls(Operator):
    bl_idname = "evacplan.show_walls"
    bl_label = "Показать невидимые стены"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        collection = scene.evacplan_simulation.hidden_walls
        if collection is not None:
            for wall in list(collection.objects):
                marker = wall.evacplan_marker
                marker.invisible_wall = False
                wall.hide_render = marker.prior_hide_render
                for layer in scene.view_layers:
                    if wall.name in layer.objects:
                        wall.hide_set(False, view_layer=layer)
                collection.objects.unlink(wall)
        return {"FINISHED"}


def floor_markers(context, floor_z, unit):
    groups = {key: [] for key in MARKERS}
    for obj in context.visible_objects:
        kind = obj.evacplan_marker.kind
        if kind not in groups or kind == "STAIR":
            continue
        dz = (obj.matrix_world.translation.z - floor_z) * unit
        if kind == "SPRINKLER":
            if not -0.05 <= dz <= 4:
                continue
            point = obj.matrix_world.translation
            if dz > 0.35 and hits_building(context.scene, context.evaluated_depsgraph_get(),
                    point - Vector((0, 0, .1 / unit)), Vector((0, 0, -1)), (dz-.25)/unit, unit):
                continue
            groups[kind].append(obj)
        elif abs(dz) <= 1.4:
            groups[kind].append(obj)
    return groups


def occupied_markers(groups):
    return [obj for kind in ("PERSON", "PEOPLE", "WORKPLACE") for obj in groups[kind]
            if occupant_count(obj.evacplan_marker)]


def summarize_walk(routes, exits, total):
    names = [obj.name for obj in exits if not obj.evacplan_marker.exit_blocked]
    names.extend(name for name in dict.fromkeys(route[-2] for route in routes) if name not in names)
    return summarize(routes, names, total)


def fire_snapshot(scene, floor_z, unit):
    data = _simulations.get(scene.as_pointer())
    if data and data[1]:
        sample = next(iter(data[1].values()))
        if abs(sample.z - floor_z) <= 0.1 / unit:
            return data[0], scene.evacplan_simulation.second
    return None


def stair_points(obj, unit):
    if obj.type != "CURVE" or len(obj.data.splines) != 1:
        return None
    spline = obj.data.splines[0]
    if spline.type != "POLY" or spline.use_cyclic_u:
        return None
    points = []
    for control_point in spline.points:
        point = obj.matrix_world @ control_point.co.to_3d()
        if not points or (points[-1] - point).length > 1e-6:
            points.append(point)
    if len(points) < 2 or abs(points[0].z - points[-1].z) * unit < 0.3:
        return None
    if points[0].z < points[-1].z:
        points.reverse()
    return points


def automatic_stair_routes(context, unit, annotated):
    depsgraph = context.evaluated_depsgraph_get()
    treads = [
        tread for obj in context.visible_objects
        if obj.type == "MESH" and obj.evacplan_marker.kind == "NONE"
        for tread in mesh_treads(obj, depsgraph, unit)
    ]
    up = Vector((0, 0, 1))

    def support(position, level):
        probe = Vector((*position.xy, level + 0.055 / unit))
        hit, floor_point, normal, *_ = context.scene.ray_cast(
            depsgraph, probe, -up, distance=0.11 / unit,
        )
        if not hit or normal.z <= 0.85:
            return None
        level_z = round(floor_point.z * unit, 3) / unit
        return Vector((*position.xy, level_z))

    def find_landing(tread, direction, rise, top):
        expected = (tread.z, tread.z + rise) if top else (tread.z - rise,)
        for distance in (0.32, 0.42, 0.58, 0.74):
            position = tread + direction * (distance / unit)
            for level in expected:
                point = support(position, level)
                if point is not None:
                    return point
        return None

    offsets = tuple(Vector((x / unit, y / unit, 0)) for x in (-0.25, 0, 0.25)
                    for y in (-0.25, 0, 0.25) if x or y)

    def landing_candidates(edge):
        def score(point):
            return sum(support(point + offset, edge.z) is not None for offset in offsets)

        candidates = [edge]
        for offset in offsets:
            for factor in (1, 2, 3):
                position = edge + offset * factor
                point = support(position, edge.z)
                if point is not None and clear_walk_segment(
                    context.scene, depsgraph, edge, point, unit, heights=(0.2, 0.65, 1.25),
                ) and all(support(edge.lerp(point, part / 4), edge.z) is not None for part in range(1, 4)):
                    candidates.append(point)
        return sorted(candidates, key=lambda point: (-score(point), (edge - point).length))

    def covered_by_annotation(points):
        midpoint = points[len(points) // 2]
        for _, manual in annotated:
            if abs(manual[0].z - points[0].z) * unit > 0.18 or abs(manual[-1].z - points[-1].z) * unit > 0.18:
                continue
            for start, end in zip(manual, manual[1:]):
                delta = end - start
                fraction = max(0.0, min(1.0, (midpoint - start).dot(delta) / delta.length_squared))
                if (start.lerp(end, fraction) - midpoint).length * unit <= 0.6:
                    return True
        return False

    detected = []
    for run in find_tread_runs(treads, unit):
        step = run[1] - run[0]
        direction = Vector((step.x, step.y, 0)).normalized()
        bottom = find_landing(run[0], -direction, step.z, False)
        top = find_landing(run[-1], direction, step.z, True)
        if bottom is None or top is None:
            continue
        entries = landing_candidates(top)
        entry = entries[0]
        landing = landing_candidates(bottom)[0]
        points = [top, *reversed(run), bottom]
        if (landing - bottom).length > 1e-6:
            points.append(landing)
        if covered_by_annotation(points):
            continue
        approaches = [[point, *points] for point in entries if (point - top).length > 1e-6]
        if (entry - top).length > 1e-6:
            approaches.append(points)
            points = [entry, *points]
        marker = SimpleNamespace(exit_blocked=False, stair_speed=0.45)
        detected.append((SimpleNamespace(name=f"Автолестница {len(detected) + 1}", evacplan_marker=marker,
                                         approaches=approaches), points))
    return detected


class StairEndpoint:
    def __init__(self, name, point, unit):
        self.name = name
        self.matrix_world = Matrix.Translation(point)
        self.evacplan_marker = SimpleNamespace(
            kind="PERSON", door_portal=False, walking_speed=1.2, reaction_delay=0,
        )
        self.scale = Vector((1.7 / unit,) * 3)


def descend_stairs(route, points, continuation, speed_on_stairs, unit):
    path, lengths, speed, delay, height, actor_name, name, count = route
    path = list(path)
    lengths = list(lengths)

    def append(point, distance):
        if (point - path[-1]).length > 1e-6:
            path.append(point)
            lengths.append(lengths[-1] + distance)

    for start, end in zip(points, points[1:]):
        append(end, (end - start).length * max(1.0, speed * unit / speed_on_stairs))
    continuation_path, continuation_lengths, continuation_speed, _, _, _, final_name, _ = continuation
    for index, point in enumerate(continuation_path[1:], 1):
        cost = continuation_lengths[index] - continuation_lengths[index - 1]
        direct = (point - path[-1]).length
        # Preserve slower timings for any subsequent staircase.
        append(point, direct + max(0.0, cost - direct) * speed / continuation_speed)
    return path, lengths, speed, delay, height, actor_name, final_name or name, count


def tool_range(marker):
    return float(marker.hose_length) if marker.kind == "FIRE_HOSE" else marker.equipment_range


def charges_left(scene, tool):
    used = sum(name == tool.name for _, _, _, name in _manual_actions.get(scene.as_pointer(), ()))
    return max(0, tool.evacplan_marker.extinguisher_charges - used)


def handheld_tools(groups):
    return groups["EXTINGUISHER"] + groups["FIRE_HOSE"]


def evacuation_routes(context, people, exits, level, unit, fires, fallback, hazard, zones, tools, events):
    """Try ordinary exits first. A rescue is committed only with a complete onward route."""
    routes = walk_routes(context, people, exits, level, unit, fires, fallback, hazard, zones)
    if not tools or not (fires or hazard) or len(routes) == len(people):
        return routes
    ready = {route[-3] for route in routes}
    available = {tool.name: tool for tool in tools if tool_range(tool.evacplan_marker) > 0
                 and (tool.evacplan_marker.kind == "FIRE_HOSE" or charges_left(context.scene, tool))}
    protected = set(_fire_inputs.get(context.scene.as_pointer(), (None, ()))[1])
    depsgraph = context.evaluated_depsgraph_get()
    cleared = set()
    release = 0.0

    def snapshot(skip):
        if not hazard:
            return None
        original, second = hazard
        return SimpleNamespace(burning=lambda cell, t: cell not in skip and original.burning(cell, t)), second

    for actor in people:
        if actor.name in ready:
            continue
        remaining = fires
        current = snapshot(set(cleared))
        if release:
            onward = walk_routes(context, [actor], exits, level, unit, remaining, fallback, current, zones)
            if onward:
                path, lengths, speed, delay, *rest = onward[0]
                routes.append((path, lengths, speed, max(delay, release), *rest))
                continue
        for tool in sorted(available.values(), key=lambda o: (o.matrix_world.translation-actor.matrix_world.translation).length):
            pickup = walk_routes(context, [actor], [tool], level, unit, remaining, hazard=current)
            if not pickup:
                continue
            path, costs, speed, delay, height, name, _, count = pickup[0]
            start = StairEndpoint("Подход", path[-1], unit)
            source_mask = None
            if hazard:
                source_mask = (SimpleNamespace(burning=lambda c, t: c in protected
                                               and hazard[0].burning(c, t)), hazard[1])
            dry = walk_routes(context, [start], exits, level, unit, remaining,
                              fallback_exits=fallback, safe_zones=zones, hazard=source_mask)
            if not dry:
                continue
            # Sample only the safe prefix up to the first burning obstruction.
            safe_points = [path[-1]]
            target = None
            for a, b in zip(dry[0][0], dry[0][0][1:]):
                steps = max(1, ceil((b-a).length * unit / 0.2))
                for i in range(1, steps+1):
                    p = a.lerp(b, i/steps)
                    cell = tuple(floor(v*unit) for v in p.xy)
                    if current and current[0].burning(cell, current[1]):
                        target = p
                    if target is not None:
                        break
                    safe_points.append(p)
                if target is not None:
                    break
            if target is None:
                continue
            stance = next((p for p in reversed(safe_points)
                           if (p-target).length*unit <= tool_range(tool.evacplan_marker)
                           and clear_walk_segment(context.scene, depsgraph, p, target, unit)), None)
            if stance is None:
                continue
            stand = StairEndpoint("Точка тушения", stance, unit)
            approach = walk_routes(context, [start], [stand], level, unit, remaining, hazard=current)
            if not approach:
                continue
            if tool.evacplan_marker.kind == "FIRE_HOSE":
                deployed = (approach[0][1][-1] + (stance-target).length) * unit
                if deployed > tool_range(tool.evacplan_marker) + 1e-5:
                    continue
            cells = {tuple(floor(v*unit) for v in target.xy)} if hazard else set()
            if not cells or cells & protected:
                continue
            after = walk_routes(context, [stand], exits, level, unit, remaining,
                                fallback, snapshot(cleared | cells), zones)
            if not after:
                continue
            delay = max(delay, release)
            pickup_at = delay + costs[-1]/speed
            path, costs = list(path), list(costs)
            for p in approach[0][0][1:]:
                costs.append(costs[-1]+(p-path[-1]).length)
                path.append(p)
            path.append(path[-1].copy())
            costs.append(costs[-1]+2*speed)
            release = delay + costs[-1]/speed
            for p in after[0][0][1:]:
                costs.append(costs[-1]+(p-path[-1]).length)
                path.append(p)
            routes.append((path, costs, speed, delay, height, name, after[0][-2], count))
            events[name] = dict(tool=tool.name, pickup=pickup_at, finish=release, cells=cells)
            if tool.evacplan_marker.kind == "EXTINGUISHER":
                events[name]["charges"] = charges_left(context.scene, tool)
            del available[tool.name]
            cleared.update(cells)
            break
    return routes


def building_walk(context, floor_z, unit, stair_routes, events=None):
    if events is None:
        events = {}
    depsgraph = context.evaluated_depsgraph_get()
    stairs = [
        (obj, points) for obj, points in stair_routes
        if not obj.evacplan_marker.exit_blocked and all(
            clear_walk_segment(context.scene, depsgraph, start, end, unit, heights=(0.65, 1.25))
            for start, end in zip(points, points[1:])
        )
    ]
    levels = [floor_z]
    for _, points in sorted(stair_routes, key=lambda item: item[1][-1].z):
        for point in (points[0], points[-1]):
            if not any(abs(level - point.z) * unit <= 0.12 for level in levels):
                levels.append(point.z)
    levels.sort()
    routes = []
    exits = []
    total = sum(occupant_count(obj.evacplan_marker) for obj in context.scene.objects
                if obj.evacplan_marker.kind in PEOPLE_KINDS)
    assigned = set()
    suffixes = {}

    for level in levels:
        marker_groups = floor_markers(context, level, unit)
        people = [obj for obj in occupied_markers(marker_groups) if obj not in assigned]
        assigned.update(people)
        active = marker_groups["EXIT"] + marker_groups["RESERVE"]
        fallback = marker_groups["CANDIDATE"] + marker_groups["TECH"] + marker_groups["WINDOW_EXIT"]
        exits.extend(active + fallback)
        safe_zones = marker_groups["SAFE_ZONE"]
        hazard = fire_snapshot(context.scene, level, unit)
        fires = () if hazard else marker_groups["FIRE"]
        connections = {}
        for obj, points in stairs:
            if abs(points[0].z - level) * unit > 0.12 or obj.name not in suffixes:
                continue
            for index, approach in enumerate([points, *getattr(obj, "approaches", ())]):
                name = obj.name if index == 0 else f"{obj.name} · подход {index}"
                connections[name] = (
                    StairEndpoint(name, approach[0], unit), approach,
                    suffixes[obj.name], obj.evacplan_marker.stair_speed,
                )

        def plan(starts, from_stairs=False):
            if not starts:
                return []
            if from_stairs and safe_zones:
                assembly_routes = walk_routes(context, starts, safe_zones, level, unit, fires, hazard=hazard)
                if assembly_routes:
                    return assembly_routes
            targets = active + [value[0] for value in connections.values()]
            floor_routes = evacuation_routes(context, starts, targets, level, unit, fires, fallback, hazard,
                                             () if connections else safe_zones,
                                             () if from_stairs else handheld_tools(marker_groups), events)
            return [
                descend_stairs(route, *connections[route[-2]][1:3], connections[route[-2]][3], unit)
                if route[-2] in connections else route
                for route in floor_routes
            ]

        routes.extend(plan(people))
        for stair, points in stairs:
            if abs(points[-1].z - level) * unit <= 0.12:
                landing = StairEndpoint(stair.name + " · площадка", points[-1], unit)
                onward = plan([landing], from_stairs=True)
                if onward:
                    suffixes[stair.name] = onward[0]
    return routes, exits, total


def suppression_cells(neighbors, point, radius, unit):
    cell = tuple(floor(value * unit) for value in point[:2])
    if cell not in neighbors:
        return set()
    return {position for position, depth in distances(neighbors, [cell]).items() if depth <= radius}


class EVACPLAN_OT_take_equipment(Operator):
    bl_idname = "evacplan.take_equipment"
    bl_label = "Взять огнетушитель или рукав"

    def execute(self, context):
        reset_scene_preview(context)
        equipment = context.active_object
        if equipment is None or equipment.evacplan_marker.kind not in {"EXTINGUISHER", "FIRE_HOSE"}:
            self.report({"ERROR"}, "Выберите огнетушитель или пожарный кран.")
            return {"CANCELLED"}
        scene = context.scene
        if equipment.evacplan_marker.kind == "EXTINGUISHER" and not charges_left(scene, equipment):
            self.report({"WARNING"}, "Огнетушитель пуст.")
            return {"CANCELLED"}
        unit = meters_per_unit(scene)
        floor_z = scene.cursor.location.z
        groups = floor_markers(context, floor_z, unit)
        people = occupied_markers(groups)
        hazard = fire_snapshot(scene, floor_z, unit)
        choices = []
        try:
            for actor in people:
                route = walk_routes(context, [actor], [equipment], floor_z, unit,
                                    () if hazard else groups["FIRE"], hazard=hazard)
                if route:
                    _, lengths, speed, delay, _, _, _, _ = route[0]
                    choices.append((lengths[-1] / speed + delay, actor.name))
        except ValueError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        if not choices:
            self.report({"ERROR"}, "Никто не может добраться до оборудования.")
            return {"CANCELLED"}
        travel, actor_name = min(choices)
        ready = scene.evacplan_simulation.second + ceil(travel)
        _picked_equipment[scene.as_pointer()] = (equipment.name, actor_name, ready, floor_z)
        return {"FINISHED"}


class EVACPLAN_OT_apply_equipment(Operator):
    bl_idname = "evacplan.apply_equipment"
    bl_label = "Потушить область у 3D-курсора"

    def execute(self, context):
        scene = context.scene
        key = scene.as_pointer()
        pickup = _picked_equipment.get(key)
        if pickup is None:
            return {"CANCELLED"}
        tool_name, _, ready, floor_z = pickup
        tool = scene.objects.get(tool_name)
        target = scene.cursor.location.copy()
        unit = meters_per_unit(scene)
        if tool is None or abs(target.z - floor_z) > 0.1 / unit:
            self.report({"ERROR"}, "Поставьте 3D-курсор в горящей области на уровне исходного пола.")
            return {"CANCELLED"}
        current_second = scene.evacplan_simulation.second
        if not fire_snapshot(scene, floor_z, unit):
            if bpy.ops.evacplan.simulate() != {"FINISHED"}:
                return {"CANCELLED"}
        if tuple(floor(value * unit) for value in target.xy) not in _simulations[key][1]:
            self.report({"ERROR"}, "Под 3D-курсором нет клетки пола в расчёте.")
            return {"CANCELLED"}
        origin = Vector((*tool.matrix_world.translation.xy, floor_z))
        limit = tool_range(tool.evacplan_marker)
        if tool.evacplan_marker.kind == "FIRE_HOSE":
            start = StairEndpoint("Кран", origin, unit)
            end = StairEndpoint("Цель", target, unit)
            try:
                route = walk_routes(context, [start], [end], floor_z, unit)
            except ValueError as error:
                self.report({"ERROR"}, str(error))
                return {"CANCELLED"}
            reachable = route and route[0][1][-1]*unit <= limit + 1e-5
        else:
            reachable = (target - origin).length*unit <= limit and clear_walk_segment(
                scene, context.evaluated_depsgraph_get(), origin, target, unit)
        if not reachable:
            self.report({"ERROR"}, "Для этого сценария цель вне зоны действия или за препятствием.")
            return {"CANCELLED"}
        action_time = max(ready, current_second)
        if tool.evacplan_marker.kind == "EXTINGUISHER" and not charges_left(scene, tool):
            self.report({"WARNING"}, "Огнетушитель пуст.")
            return {"CANCELLED"}
        cell = tuple(floor(value * unit) for value in target.xy)
        if cell in _fire_inputs[key][1]:
            self.report({"WARNING"}, "Выберите горящий участок рядом с очагом.")
            return {"CANCELLED"}
        actions = _manual_actions.setdefault(key, [])
        actions.append((action_time, tuple(target), 1.0, tool_name))
        try:
            status = bpy.ops.evacplan.simulate()
        except RuntimeError:
            actions.pop()
            raise
        if status != {"FINISHED"}:
            actions.pop()
            return {"CANCELLED"}
        result, positions, _ = _simulations[key]
        if not any(time == action_time and cell in result.fire
                   for cell, time in result.cleared.items()
                   if (positions[cell] - target).length * unit <= 2):
            self.report({"INFO"}, "Область обработана. На этот момент в ней могло не быть огня.")
        scene.evacplan_simulation.second = action_time
        _picked_equipment.pop(key, None)
        return {"FINISHED"}


class EVACPLAN_OT_acoustic(Operator):
    bl_idname = "evacplan.acoustic"
    bl_label = "Применить акустическое тушение у курсора"

    def execute(self, context):
        scene = context.scene
        key = scene.as_pointer()
        settings = scene.evacplan_simulation
        target = scene.cursor.location.copy()
        unit = meters_per_unit(scene)
        snapshot = fire_snapshot(scene, target.z, unit)
        cell = tuple(floor(value * unit) for value in target.xy)
        if not snapshot or not snapshot[0].burning(cell, settings.second):
            self.report({"WARNING"}, "Рассчитайте пожар и поставьте курсор на горящую клетку пола.")
            return {"CANCELLED"}
        if acoustic_score(settings.acoustic_preset, settings.acoustic_method) < 0.5:
            self.report({"INFO"}, "Модель прогнозирует, что пламя сохранится.")
            return {"FINISHED"}
        second = settings.second
        actions = _manual_actions.setdefault(key, [])
        actions.append((second, tuple(target), 0.0, "Акустическое тушение"))
        try:
            status = bpy.ops.evacplan.simulate()
        except RuntimeError:
            actions.pop()
            raise
        if status != {"FINISHED"}:
            actions.pop()
            return {"CANCELLED"}
        settings.second = second
        self.report({"INFO"}, "По прогнозу модели клетка потушена.")
        return {"FINISHED"}


class EVACPLAN_OT_reset_equipment(Operator):
    bl_idname = "evacplan.reset_equipment"
    bl_label = "Сбросить ручное тушение"

    def execute(self, context):
        key = context.scene.as_pointer()
        _manual_actions.pop(key, None)
        _picked_equipment.pop(key, None)
        _simulations.pop(key, None)
        return {"FINISHED"}


class EVACPLAN_OT_compare_exits(Operator):
    bl_idname = "evacplan.compare_exits"
    bl_label = "Сравнить возможные выходы"

    def execute(self, context):
        reset_scene_preview(context)
        scene = context.scene
        key = scene.as_pointer()
        _exit_comparisons.pop(key, None)
        unit = meters_per_unit(scene)
        floor_z = scene.cursor.location.z
        groups = floor_markers(context, floor_z, unit)
        people = occupied_markers(groups)
        exits = groups["EXIT"] + groups["RESERVE"]
        candidates = [obj for obj in groups["CANDIDATE"] + groups["WINDOW_EXIT"]
                      if not obj.evacplan_marker.exit_blocked]
        total = sum(occupant_count(obj.evacplan_marker) for obj in people)
        if not total or not candidates:
            self.report({"ERROR"}, "Добавьте людей и хотя бы один незаблокированный возможный выход.")
            return {"CANCELLED"}
        if total > 500 or len(candidates) > 12:
            self.report({"ERROR"}, "За один раз можно сравнить до 12 мест для выхода и до 500 человек.")
            return {"CANCELLED"}
        try:
            baseline_routes = walk_routes(context, people, exits, floor_z, unit, groups["FIRE"],
                                          safe_zones=groups["SAFE_ZONE"])
            baseline = summarize_walk(baseline_routes, exits, total)
            variants = []
            for candidate in candidates:
                variant_exits = [*exits, candidate]
                routes = walk_routes(context, people, variant_exits, floor_z, unit, groups["FIRE"],
                                     safe_zones=groups["SAFE_ZONE"])
                summary = summarize_walk(routes, variant_exits, total)
                variants.append((candidate.name, summary))
        except ValueError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        variants.sort(key=lambda item: (-item[1].reached, item[1].duration, item[0]))
        _exit_comparisons[key] = (baseline, variants)
        return {"FINISHED"}


class EVACPLAN_OT_check_equipment(Operator):
    bl_idname = "evacplan.check_equipment"
    bl_label = "Проверить доступ и охват"

    def execute(self, context):
        reset_scene_preview(context)
        scene = context.scene
        key = scene.as_pointer()
        _equipment_checks.pop(key, None)
        floor_z = scene.cursor.location.z
        unit = meters_per_unit(scene)
        groups = floor_markers(context, floor_z, unit)
        people = occupied_markers(groups)
        equipment = [obj for kind in ("EXTINGUISHER", "FIRE_HOSE", "SPRINKLER") for obj in groups[kind]]
        total = sum(occupant_count(obj.evacplan_marker) for obj in people)
        if not total or not equipment:
            self.report({"ERROR"}, "Добавьте людей и метки средств пожаротушения.")
            return {"CANCELLED"}
        results = []
        for obj in equipment:
            marker = obj.evacplan_marker
            limit = tool_range(marker)
            if marker.kind == "SPRINKLER":
                if not marker.sprinkler_operating or not limit:
                    description = "недоступен" if not marker.sprinkler_operating else "радиус не задан"
                else:
                    center = obj.matrix_world.translation.xy
                    covered = sum(
                        occupant_count(person.evacplan_marker) for person in people
                        if (person.matrix_world.translation.xy - center).length * unit <= limit
                    )
                    description = f"в радиусе {covered}/{total} чел."
            else:
                try:
                    routes = walk_routes(context, people, [obj], floor_z, unit)
                except ValueError as error:
                    self.report({"ERROR"}, str(error))
                    return {"CANCELLED"}
                covered = sum(route[-1] for route in routes
                              if not limit or route[1][-1] * unit <= limit)
                description = f"в пределах {limit:g} м: {covered}/{total}" if limit else f"есть путь: {covered}/{total}"
                if routes:
                    nearest = min(route[1][-1] for route in routes) * unit
                    description += f" · ближайший путь {nearest:.1f} м"
            results.append((obj.name, description))
        _equipment_checks[key] = results
        return {"FINISHED"}


def adapt_to_fire(context, routes, groups, level, unit, events, base):
    """Build the playback in fire-event order, keeping the travelled prefix at each decision."""
    key = context.scene.as_pointer()
    fire = copy(_simulations[key][0])
    _live_fires[key] = (fire, base)
    graph, sources, manual, sprinklers = _fire_inputs[key]
    actions = list(manual)
    applied = set()
    paths = []
    for path, costs, speed, delay, height, actor, exit_name, count in routes:
        for i in range(count):
            name = actor if i == 0 else f"{actor} · {i+1}"
            paths.append((path, costs, speed, delay+i*DEPARTURE_INTERVAL, height, name, exit_name, 1))
    times = []
    seen = set()

    def schedule(t):
        if t >= 0 and t not in seen:
            seen.add(t)
            heappush(times, t)

    def schedule_fire(after):
        for t in set(fire.fire.values()) | set(fire.cleared.values()):
            if t-base > after:
                schedule(t-base)

    schedule_fire(-1)
    schedule(0)
    for event in events.values():
        schedule(event["finish"])
    for path, costs, speed, delay, *_ in paths:
        for i in range(1, len(path)):
            if abs(path[i].z-level)*unit < 0.12 <= abs(path[i-1].z-level)*unit:
                schedule(delay+costs[i]/speed)
    exits = groups["EXIT"] + groups["RESERVE"]
    fallback = groups["CANDIDATE"] + groups["TECH"] + groups["WINDOW_EXIT"]
    while times:
        t = heappop(times)
        changed = False
        for name, event in events.items():
            if event["finish"] == t and name not in applied:
                applied.add(name)
                if event.get("charges") == 1:
                    event["drop"] = t
                actions.append((base+t, event["cells"]))
                changed = True
        if changed:
            fire.fire, fire.cleared = fire_history(graph, sources, 6.0, actions, sprinklers,facade=fire.flow.facade)
            if getattr(fire,"flow",None) and fire.flow.fuel:
                fire.smoke=fire.flow.smoke(step=2.,fire=fire.fire)
            schedule_fire(t)
        for index, route in enumerate(paths):
            path, costs, speed, delay, height, name, exit_name, count = route
            point, _, _, distance = route_pose(route, t)
            if abs(point.z-level)*unit > 0.12 or (exit_name and distance >= costs[-1]):
                continue
            end = bisect_right(costs, distance)
            tail = None
            obstructed = False
            prev, prev_cost = point, distance
            for j in range(end, len(path)):
                dest = path[j]
                if abs(dest.z-level)*unit > 0.12:
                    tail = j-1
                    break
                steps = max(1, ceil((dest-prev).length*unit/0.2))
                for step in range(steps+1):
                    frac = step/steps
                    p = prev.lerp(dest, frac)
                    cell = tuple(floor(v*unit) for v in p.xy)
                    arrival = delay + (prev_cost+(costs[j]-prev_cost)*frac)/speed
                    if fire.burning(cell, base+t) and not any(
                        cell in event["cells"] and event["finish"] <= arrival
                        for event in events.values()
                    ):
                        obstructed = True
                        break
                prev, prev_cost = dest, costs[j]
            if exit_name and not obstructed:
                continue
            if not exit_name and not changed and base+t not in fire.cleared.values():
                continue
            held = events.get(name)
            if held and name not in applied:
                if held["pickup"] > t:
                    if held.get("previous"):
                        events[name] = held["previous"]
                        applied.add(name)
                    else:
                        del events[name]
                else:
                    held["finish"] = float("inf")
                    held["cells"] = set()
            used = {event["tool"] for latest in events.values() for event in tool_history(latest)}
            tools = [o for o in handheld_tools(groups) if o.name not in used]
            actor = StairEndpoint(name, point, unit)
            actor.evacplan_marker.walking_speed = speed*unit
            targets = list(exits)
            landing = None
            if tail is not None and tail >= 0:
                landing = StairEndpoint("Переход между этажами", path[tail], unit)
                targets.append(landing)
            next_events = {}
            can_pick_up = name not in events or "drop" in events[name]
            options = evacuation_routes(context, [actor], targets, level, unit, (), fallback,
                                        (fire, base+t), () if landing else groups["SAFE_ZONE"],
                                        tools if can_pick_up else (), next_events)
            prefix, lengths = list(path[:end]), list(costs[:end])
            cut = max(distance, (t-delay)*speed)
            if cut > lengths[-1]:
                prefix.append(point)
                lengths.append(cut)
            target_name = None
            if options:
                onward, extra, _, _, _, _, target_name, _ = options[0]
                prefix.extend(onward[1:])
                lengths.extend(cut+c for c in extra[1:])
                if landing and target_name == landing.name:
                    target_name = exit_name
                    offset = lengths[-1]-costs[tail]
                    prefix.extend(path[tail+1:])
                    lengths.extend(offset+c for c in costs[tail+1:])
                if name in next_events:
                    event = next_events[name]
                    for field in ("pickup", "finish"):
                        event[field] += max(delay,t)
                    event["previous"] = events.get(name)
                    events[name] = event
                    applied.discard(name)
                    schedule(event["finish"])
            paths[index] = (prefix, lengths, speed, delay, height, name, target_name, count)
    return paths


def scene_stairs(context, unit):
    scene = context.scene
    annotated = [(obj, stair_points(obj, unit)) for obj in context.visible_objects
                 if obj.evacplan_marker.kind == "STAIR"]
    annotated = [(obj, points) for obj, points in annotated if points]
    detected = automatic_stair_routes(context, unit, annotated) if scene.evacplan_simulation.automatic_stairs else []
    _detected_stair_count[scene.as_pointer()] = len(detected)
    return annotated + detected


class EVACPLAN_OT_walk(Operator):
    bl_idname = "evacplan.walk"
    bl_label = "Запустить эвакуацию"
    bl_description = "Найти маршрут к доступному выходу в обход стен и очагов"

    def execute(self, context):
        scene = context.scene
        reset_walkthrough(scene.as_pointer())
        context.view_layer.update()
        _walk_summaries.pop(scene.as_pointer(), None)
        if context.area is not None:
            context.area.tag_redraw()
        floor_z = scene.cursor.location.z
        unit = meters_per_unit(scene)
        groups = floor_markers(context, floor_z, unit)
        base = scene.evacplan_simulation.second
        people = occupied_markers(groups)
        exits = groups["EXIT"] + groups["RESERVE"]
        fallback_exits = groups["CANDIDATE"] + groups["TECH"] + groups["WINDOW_EXIT"]
        stairs = scene_stairs(context, unit)
        multi_fire = (scene.evacplan_simulation.smoke_response or scene.evacplan_simulation.extended or
                      scene.evacplan_simulation.layered or any(advanced.automatic(o) or o.evacplan_marker.collapse_after>0 for o in context.visible_objects) or
                      scene.evacplan_simulation.theta or scene.evacplan_simulation.detailed or
                      (scene.evacplan_simulation.glass_break and any(glass.is_pane(o) for o in context.visible_objects)) or
                      scene.as_pointer() in fds_motion.locations or
                      (stairs and any(o.evacplan_marker.kind == "FIRE" for o in context.visible_objects)))
        if groups["FIRE"] and not multi_fire:
            if bpy.ops.evacplan.simulate() != {"FINISHED"}:
                return {"CANCELLED"}
            scene.evacplan_simulation.second = base
        if not stairs and (not people or not (exits or fallback_exits or (multi_fire and groups["SAFE_ZONE"]))):
            self.report({"ERROR"}, "На уровне курсора нужны люди и хотя бы один выход.")
            return {"CANCELLED"}
        events = {}
        try:
            if multi_fire:
                routes, exits, total, history = building_fire.run(context, stairs, unit, base, events)
                _building_fires[scene.as_pointer()] = (history, base)
                fallback_exits = []
            elif stairs:
                routes, exits, total = building_walk(context, floor_z, unit, stairs, events)
                fallback_exits = []
            else:
                hazard = fire_snapshot(scene, floor_z, unit)
                routes = evacuation_routes(context, people, exits, floor_z, unit,
                                     () if hazard else groups["FIRE"], fallback_exits, hazard,
                                     groups["SAFE_ZONE"], handheld_tools(groups), events)
                total = sum(occupant_count(obj.evacplan_marker) for obj in scene.objects
                            if obj.evacplan_marker.kind in PEOPLE_KINDS)
        except ValueError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        if total > 500:
            self.report({"ERROR"}, "Предпросмотр поддерживает до 500 человек.")
            return {"CANCELLED"}
        if groups["FIRE"] and not multi_fire:
            assigned = {r[-3] for r in routes}
            for person in people:
                if person.name in assigned:
                    continue
                marker = person.evacplan_marker
                point = Vector((*person.matrix_world.translation.xy, floor_z))
                height = abs(person.scale.z) if marker.kind == "PERSON" else 1.7/unit
                routes.append(([point], [0.0], marker.walking_speed/unit,
                               personal_delay(scene,marker) + behavior_delay(scene), height, person.name,
                               None, occupant_count(marker)))
            try:
                routes = adapt_to_fire(context, routes, groups, floor_z, unit, events, base)
            except ValueError as error:
                reset_walkthrough(scene.as_pointer())
                self.report({"ERROR"}, str(error))
                return {"CANCELLED"}
        summary = summarize_walk([r for r in routes if r[-2]], exits + fallback_exits, total)
        _walk_summaries[scene.as_pointer()] = summary
        if not routes:
            self.report({"ERROR"}, "Доступный маршрут не найден. Проверьте блокировки, проёмы и очаги.")
            return {"CANCELLED"}

        movers = {}
        for route in routes:
            name = route[-3]
            obj = scene.objects.get(name)
            if obj is not None and obj.evacplan_marker.kind == "PERSON" and obj.type == "MESH":
                movers[name] = (obj, obj.matrix_basis.copy(), obj.matrix_world.to_scale())
        for event in (item for latest in events.values() for item in tool_history(latest)):
            tool = scene.objects[event["tool"]]
            if tool.evacplan_marker.kind == "FIRE_HOSE":
                event.update(hose=True, origin=tool.matrix_world.translation.copy())
                continue
            movers[tool.name] = (tool, tool.matrix_basis.copy(), tool.matrix_world.to_scale())
        _rescue_events[scene.as_pointer()] = events
        _walking_objects[scene.as_pointer()] = movers
        mesh = person_mesh()
        mesh.calc_loop_triangles()
        triangles = ([], [])
        for triangle in mesh.loop_triangles:
            material = mesh.polygons[triangle.polygon_index].material_index
            triangles[material].extend(mesh.vertices[index].co.copy() for index in triangle.vertices)
        bpy.data.meshes.remove(mesh)
        duration = max(summary.duration, max(r[3]+r[1][-1]/r[2] for r in routes))
        if scene.as_pointer() in _live_fires:
            live, offset = _live_fires[scene.as_pointer()]
            duration = max(duration, max(live.sprinkler_times.values(), default=0) - offset)
        if multi_fire:
            result = history[0]
            if result.flow.ignored:
                self.report({"WARNING"},"Очаг в безопасной зоне исключён из расчёта")
            duration = max(duration, max(result.smoke.values(), default=0)-base,
                           max(result.fire.values(), default=0)-base, max(result.cleared.values(), default=0)-base)
            from .breathing import finish
            duration=max(duration,max((t+1-base for t,_ in result.fallen.values()),default=0))
            duration=max(duration,max(result.flow.glass.broken.values(),default=0)+1.25-base)
            duration = finish(result,routes,base,duration)
            advanced.health(result,routes,base,duration,scene.evacplan_simulation)
            for job in result.carries:
                if job.delivered:
                    duration=max(duration,job.end+1.2)
        doors = [o for o in context.visible_objects if o.evacplan_marker.kind in EXIT_KINDS]
        review.door_times[scene.as_pointer()] = review.crossings(routes, doors, unit)
        hist=history[0] if multi_fire else None
        engineering.analyze(scene,summary,hist,base,routes,duration)
        risk.on_walk(scene,summary,hist,routes)
        _walkthroughs[scene.as_pointer()] = (monotonic(), routes, triangles, duration)
        if scene.evacplan_simulation.preview_first:
            _paused_elapsed[scene.as_pointer()]=0.
        playback.rates[scene.as_pointer()] = int(scene.evacplan_simulation.play_rate)
        if scene.evacplan_simulation.subject not in {r[-3] for r in routes}:
            scene.evacplan_simulation.subject = routes[0][-3]
        if not bpy.app.background and not bpy.app.timers.is_registered(redraw_walkthrough):
            bpy.app.timers.register(redraw_walkthrough)
        without_route = total - summary.reached
        if without_route:
            self.report({"WARNING"}, f"Не завершили эвакуацию: {without_route} чел.")
        return {"FINISHED"}


class EVACPLAN_OT_pause_walk(Operator):
    bl_idname = "evacplan.pause_walk"
    bl_label = "Пауза / Продолжить"

    @classmethod
    def poll(cls, context):
        return context.scene.as_pointer() in _walkthroughs

    def execute(self, context):
        key = context.scene.as_pointer()
        started, routes, triangles, duration = _walkthroughs[key]
        if key in _paused_elapsed:
            started = monotonic() - _paused_elapsed.pop(key)/playback.rates.get(key,1)
            _walkthroughs[key] = (started, routes, triangles, duration)
            if not bpy.app.background and not bpy.app.timers.is_registered(redraw_walkthrough):
                bpy.app.timers.register(redraw_walkthrough)
        else:
            elapsed = preview_elapsed(key)
            _paused_elapsed[key] = elapsed
            move_walkthrough_people(key, started + elapsed)
        if context.area:
            context.area.tag_redraw()
        return {"FINISHED"}


class EVACPLAN_OT_clear_walk(Operator):
    bl_idname = "evacplan.clear_walk"
    bl_label = "Остановить"
    bl_description = "Завершить симуляцию и вернуть людей и оборудование на исходные места"

    def execute(self, context):
        reset_scene_preview(context)
        if context.area is not None:
            context.area.tag_redraw()
        return {"FINISHED"}


class EVACPLAN_OT_mark_stairs(Operator):
    bl_idname = "evacplan.mark_stairs"
    bl_label = "Назначить лестничный маршрут"
    bl_description = "Отметить выделенную полилинию с концами на уровнях двух этажей"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = context.active_object
        if obj is None or not stair_points(obj, meters_per_unit(context.scene)):
            self.report({"ERROR"}, "Выберите кривую из одной открытой полилинии между этажами.")
            return {"CANCELLED"}
        obj.evacplan_marker.kind = "STAIR"
        return {"FINISHED"}


def detector_lines(result):
    if result.detectors:
        yield ("Первый сигнал: дым не обнаружен" if result.alarm_time is None
               else f"Первый сигнал: {result.alarm_time:g} с")
    for name, (smoke, fire) in result.detectors.items():
        smoke_text = "не достиг" if smoke is None else f"{smoke:g} с"
        fire_text = "не достиг" if fire is None else f"{fire:g} с"
        yield f"{name} · дым: {smoke_text} · огонь: {fire_text}"


class EVACPLAN_OT_simulate(Operator):
    bl_idname = "evacplan.simulate"
    bl_label = "Рассчитать распространение"

    def execute(self, context):
        reset_scene_preview(context)
        scene = context.scene
        unit = meters_per_unit(scene)
        floor_z = scene.cursor.location.z
        markers = [
            obj for obj in scene.objects
            if obj.evacplan_marker.kind in {"FIRE", "DETECTOR", *ACTIVE_EXIT_KINDS, "TECH", *PEOPLE_KINDS}
            and abs(obj.matrix_world.translation.z - floor_z) <= 2 / unit
            and (obj.evacplan_marker.kind not in PEOPLE_KINDS or occupant_count(obj.evacplan_marker) > 0)
            and not (obj.evacplan_marker.kind in EXIT_KINDS and obj.evacplan_marker.exit_blocked)
        ]
        kinds = {obj.evacplan_marker.kind for obj in markers}
        wait_for_alarm = scene.evacplan_simulation.wait_for_alarm
        if wait_for_alarm and "DETECTOR" not in kinds:
            self.report({"ERROR"}, "Добавьте датчик дыма на уровне пола выбранного этажа.")
            return {"CANCELLED"}
        if "FIRE" not in kinds:
            self.report({"ERROR"}, "На этаже нужен хотя бы один очаг.")
            return {"CANCELLED"}
        if sum(occupant_count(obj.evacplan_marker) for obj in markers if obj.evacplan_marker.kind in PEOPLE_KINDS) > 500:
            self.report({"ERROR"}, "Учебная симуляция поддерживает до 500 человек на этаже.")
            return {"CANCELLED"}

        groups = floor_markers(context, floor_z, unit)
        sprinklers = [obj for obj in groups["SPRINKLER"] if obj.evacplan_marker.sprinkler_operating
                      and obj.evacplan_marker.equipment_range > 0]
        actions = [action for action in _manual_actions.get(scene.as_pointer(), ())
                   if abs(action[1][2] - floor_z) <= 0.1 / unit]
        points = [obj.matrix_world.translation for obj in markers]
        bounds = points + [obj.matrix_world.translation for obj in sprinklers] + [Vector(a[1]) for a in actions]
        try:
            positions, neighbors = scenario_grid(context, bounds, floor_z, unit)
        except ValueError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        sources, exits, zones, detectors = [], [], [], []
        for obj, point in zip(markers, points):
            cell = (floor(point.x * unit), floor(point.y * unit))
            if cell not in neighbors:
                self.report({"ERROR"}, f"Под меткой «{obj.name}» не найден пол на уровне курсора.")
                return {"CANCELLED"}
            marker = obj.evacplan_marker
            if marker.kind == "FIRE":
                sources.append(cell)
            elif marker.kind == "DETECTOR":
                detectors.append((obj.name, cell))
            elif marker.kind in EXIT_KINDS:
                exits.append(cell)
            else:
                zones.append((obj.name, cell, occupant_count(marker), marker.walking_speed,
                              personal_delay(scene,marker) + behavior_delay(scene)))

        # Illustrative delays per grid step, with no physical interpretation.
        manual = [(time, suppression_cells(neighbors, target, radius, unit)
                   - (set(sources) if name != "Акустическое тушение" else set()))
                  for time, target, radius, name in actions]
        heads = []
        for obj in sprinklers:
            point = obj.matrix_world.translation
            cell = tuple(floor(v*unit) for v in point.xy)
            cells = suppression_cells(neighbors, point, obj.evacplan_marker.equipment_range, unit)
            heads.append((obj.name, cell, cells))
        from .airflow import Flow
        fuel=set()
        air,_,_=dynamics.environment(context.visible_objects,positions,neighbors,set(),unit,fuel)
        gates,_,_=advanced.structures(context,positions,neighbors,unit)
        flow=Flow(context,positions,unit,air,neighbors,sources,1.,fuel=fuel)
        spread,sources=flow.spread,flow.sources
        for a,b in gates:
            if b in spread[a]:spread[a].remove(b)
            if b in flow.air[a]:flow.air[a].remove(b)
        smoke=flow.smoke(gates,2.)
        times, watered, water_actions = smoke_sprinklers(smoke, heads)
        manual.extend(water_actions)
        if flow.fuel or flow.glass.panes:
            fire,_=fire_history(spread,sources,6.,manual,(),facade=flow.facade)
            smoke=flow.smoke(gates,2.,fire)
        result = simulate(neighbors, sources, exits, zones, 1.0, smoke_step=2.0, fire_step=6.0,
                          manual=manual, detectors=detectors, wait_for_alarm=wait_for_alarm,
                          spread=spread,smoke=smoke,facade=flow.facade)
        flow.attach(result)
        if flow.ignored:
            self.report({"WARNING"},"Очаг в безопасной зоне исключён из расчёта")
        result.sprinkler_times, result.watered = times, watered
        _fire_inputs[scene.as_pointer()] = (spread, sources, manual, ())
        report = bpy.data.texts.get("EvacSim — отчёт") or bpy.data.texts.new("EvacSim — отчёт")
        report.clear()
        report.write(
            "EvacSim — доля успешных эвакуаций в учебной симуляции\n"
            f"На каждого человека выполнено {TRIALS} прогонов.\n"
            "Результат зависит от правил модели. Медицинская вероятность выживания не рассчитывается.\n\n"
        )
        report.write("Старт после сигнала\n" if wait_for_alarm else "Старт с начала сценария\n")
        for line in detector_lines(result):
            report.write(line + "\n")
        for name, time in times.items():
            report.write(f"{name} · пуск по дыму через {time:g} с от начала сценария\n")
        report.write("Доля неудачных прогонов характеризует только этот сценарий. Годовой риск рассчитывается отдельно в панели «Индивидуальный пожарный риск».\n\n")
        for index, (name, number, successes) in enumerate(result.people, 1):
            report.write(f"{index}. {name} · человек {number}: {successes / TRIALS:.0%} ({successes}/{TRIALS})\n")
            report.write(f"   Не дошёл: {TRIALS - successes}/{TRIALS} ({1 - successes / TRIALS:.0%})\n")
        _simulations[scene.as_pointer()] = (result, positions, unit)
        scene.evacplan_simulation.second = 0
        scene.evacplan_simulation.person = 1
        return {"FINISHED"}


class EVACPLAN_OT_add_marker(Operator):
    bl_idname = "evacplan.add_marker"
    bl_label = "Добавить метку EvacSim"
    bl_description = "Добавить метку в позицию 3D-курсора"
    bl_options = {"REGISTER", "UNDO"}

    kind: EnumProperty(items=[(key, label, "") for key, (label, _, _) in MARKERS.items() if key != "STAIR"])

    @classmethod
    def poll(cls, context):
        return context.mode == "OBJECT"

    def execute(self, context):
        label, display_type, color = MARKERS[self.kind]
        if self.kind == "WINDOW_EXIT":
            scene = context.scene
            height = scene.cursor.location.z * meters_per_unit(scene) - scene.evacplan_simulation.ground_level
            if not 0 <= height <= 1.4:
                self.report({"ERROR"}, "Выход через окно ставится на нижнюю кромку проёма первого этажа.")
                return {"CANCELLED"}
        mesh = None
        if self.kind == "PERSON":
            mesh = person_mesh()
        elif self.kind in EQUIPMENT_KINDS:
            mesh = equipment_mesh(self.kind)
        marker = bpy.data.objects.new("Человек" if self.kind == "PERSON" else label, mesh)
        context.scene.collection.objects.link(marker)
        marker.location = context.scene.cursor.location
        if mesh is None:
            marker.empty_display_type = display_type
            marker.empty_display_size = 0.5
        marker.color = color
        marker.show_name = True
        marker.show_in_front = True
        marker.evacplan_marker.kind = self.kind
        if self.kind in EXIT_KINDS:
            marker.scale = (1.0 / meters_per_unit(context.scene),) * 3
            marker.evacplan_marker.door_portal = self.kind in {"EXIT", "RESERVE", "TECH"}
        elif self.kind == "SAFE_ZONE":
            unit = meters_per_unit(context.scene)
            marker.location.z += 0.25 / unit
            marker.scale = (2.5 / unit, 2.5 / unit, 0.5 / unit)
        elif self.kind == "PERSON":
            marker.scale = (1.7 / meters_per_unit(context.scene),) * 3
        elif self.kind in EQUIPMENT_KINDS:
            marker.scale = (1.0 / meters_per_unit(context.scene),) * 3
            marker.evacplan_marker.equipment_range = {
                "EXTINGUISHER": 2.0, "FIRE_HOSE": 15.0, "SPRINKLER": 1.5,
            }[self.kind]
        for selected in context.selected_objects:
            selected.select_set(False)
        marker.select_set(True)
        context.view_layer.objects.active = marker
        return {"FINISHED"}


class EVACPLAN_PT_scenario(Panel):
    bl_label = "Сценарий эвакуации"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "EvacSim"

    def draw(self, context):
        layout = self.layout
        header,body=layout.panel("ep_audit",default_closed=False)
        header.label(text="Аудит и сравнение")
        if body:audit.panel(body,context)
        header,body=layout.panel("ep_advanced",default_closed=True)
        header.label(text="Люди, дым и наблюдение")
        if body:
            settings=context.scene.evacplan_simulation
            for prop in ("outdoor_enabled","extended","layered","color_people","auto_slice","preview_first","planned"):
                body.prop(settings,prop)
            if settings.extended:body.prop(settings,"fatal_factor")
            if context.active_object and context.active_object.evacplan_marker.kind in PEOPLE_KINDS:
                body.prop(context.active_object.evacplan_marker,"team")
            if context.scene.as_pointer() in _building_fires:
                body.prop(settings,"slice_z",text="Высота пола для замера")
                body.operator("evacplan.probe")
                info=_building_fires[context.scene.as_pointer()][0][0]
                body.label(text=f"Травмы · {len(info.injuries)}   Условная гибель · {len(info.fatal)}")
                body.label(text=f"Открыто дверей · {len(info.opened)}   Обрушения · {len(info.fallen)}")
        header,body = layout.panel("ep_templates",default_closed=True)
        header.label(text="Примеры зданий",icon="HOME")
        if body:
            body.prop(context.scene.evacplan_simulation,"template")
            body.operator("evacplan.template")
        header,body=layout.panel("ep_bim",default_closed=True)
        header.label(text="IFC, DXF и проверка планировки")
        if body:
            body.operator("evacplan.dxf")
            body.operator("evacplan.recognize")
            bim.panel(body,context.scene)
        header,body = layout.panel("ep_fds",default_closed=True)
        header.label(text="FDS и Smokeview")
        if body:
            solver.panel(body,context.scene)
        header,body = layout.panel("ep_risk",default_closed=False)
        header.label(text="Индивидуальный пожарный риск")
        if body:
            engineering.panel(body,context.scene)
            cfg = context.scene.evacplan_simulation
            body.prop(cfg,"site_kind")
            if cfg.site_kind == "CIVIL":
                risk.panel(body,context.scene)
            else:
                site_checks.industrial_panel(body,context.scene)
        header,body = layout.panel("ep_gap",default_closed=True)
        header.label(text="Противопожарные расстояния")
        if body:
            site_checks.gap_panel(body,context.scene.evacplan_simulation)
        header, body = layout.panel("ep_design",default_closed=False)
        header.label(text="Новые выходы · ИИ",icon="LIGHT")
        if body:
            designer.panel(body,context.scene)
        header,body = layout.panel("ep_markers",default_closed=True)
        header.label(text="Добавить в позицию 3D-курсора",icon="ADD")
        if body:
            buttons = body.column(align=True)
            for kind, (label, _, _) in MARKERS.items():
                if kind != "STAIR":
                    buttons.operator("evacplan.add_marker", text=label).kind = kind

        selected = context.active_object
        if selected and selected.evacplan_marker.kind == "FIRE_HOSE":
            hose = layout.box()
            hose.label(text="Длина рукава · " + selected.name)
            hose.prop(selected.evacplan_marker, "hose_length", expand=True)

        counts = {kind: 0 for kind in MARKERS}
        people = 0
        for obj in context.scene.objects:
            marker = obj.evacplan_marker
            if marker.kind in counts:
                counts[marker.kind] += 1
            if marker.kind in PEOPLE_KINDS:
                people += occupant_count(marker)
        summary = layout.box()
        summary.label(text=f"Людей: {people} · Основных: {counts['EXIT']} · Запасных: {counts['RESERVE']}")
        summary.label(text=f"Возможных выходов: {counts['CANDIDATE']} · Очагов: {counts['FIRE']}")
        summary.label(text=f"Рабочих мест: {counts['WORKPLACE']}")

        geometry = layout.box()
        geometry.operator("evacplan.hide_wall")
        geometry.operator("evacplan.mark_stairs")
        geometry.prop(context.scene.evacplan_simulation, "automatic_stairs")
        detected = _detected_stair_count.get(context.scene.as_pointer())
        if detected is not None:
            geometry.label(text=f"Найдено автоматически: {detected}")
        hidden_walls = context.scene.evacplan_simulation.hidden_walls
        if hidden_walls is not None and hidden_walls.objects:
            geometry.operator("evacplan.show_walls")

        simulation = layout.box()
        simulation.label(text="Эвакуация и учебная симуляция пожара")
        simulation.label(text="Поставьте 3D-курсор на уровень пола")
        simulation.prop(context.scene.evacplan_simulation, "ground_level")
        simulation.prop(context.scene.evacplan_simulation, "behavior_profile")
        if behavior_delay(context.scene):
            simulation.label(text=f"Добавка к задержке группы: {behavior_delay(context.scene):.1f} с")
        simulation.prop(context.scene.evacplan_simulation,"theta")
        cfg = context.scene.evacplan_simulation
        if cfg.outdoor_enabled:
            wind=simulation.box()
            wind.label(text="Ветер на улице")
            wind.prop(cfg,"wind_speed")
            wind.prop(cfg,"wind_direction")
            wind.prop(cfg,"window_fire")
            wind.prop(cfg,"glass_break")
            if cfg.glass_break:wind.prop(cfg,"glass_temperature")
            wind.label(text="0° +X   90° +Y   180° −X   270° −Y")
            wind.label(text="После изменения запустите расчёт")
        simulation.prop(cfg,"smoke_response")
        if cfg.smoke_response:
            simulation.prop(cfg,"smoke_load")
            simulation.prop(cfg,"fed_limit")
            simulation.prop(cfg,"rescue_people")
            if cfg.rescue_people:
                simulation.prop(cfg,"rescue_radius")
                if not any(o.evacplan_marker.kind=="SAFE_ZONE" for o in context.visible_objects):
                    simulation.label(text="Для выноса отметьте безопасную зону",icon="INFO")
        simulation.prop(context.scene.evacplan_simulation,"detailed")
        if context.scene.evacplan_simulation.detailed:
            simulation.prop(context.scene.evacplan_simulation,"crowd_physics")
        simulation.prop(context.scene.evacplan_simulation,"skip_personal_delay")
        simulation.operator("evacplan.walk", icon="PLAY")
        key = context.scene.as_pointer()
        if key in _walkthroughs:
            controls = simulation.row(align=True)
            paused = key in _paused_elapsed
            if paused or preview_elapsed(key) < _walkthroughs[key][3]:
                controls.operator("evacplan.pause_walk", text="Продолжить" if paused else "Пауза",
                                  icon="PLAY" if paused else "PAUSE")
            controls.operator("evacplan.clear_walk", icon="CANCEL")
            playback.panel(simulation,context.scene,_walkthroughs[key],preview_elapsed(key))
            publish.panel(simulation,key)
            if key in _walkthroughs and key not in audit.runs:
                simulation.operator("evacplan.web")
        preview = _walkthroughs.get(key)
        source = _building_fires.get(key) or _live_fires.get(key)
        review.panel(simulation, context.scene, preview, preview_elapsed(key) if preview else 0,
                     source[1] if source else 0)
        simulation.prop(context.scene.evacplan_simulation, "wait_for_alarm")
        simulation.operator("evacplan.simulate")
        data = _simulations.get(context.scene.as_pointer())
        if data is not None:
            result = data[0]
            settings = context.scene.evacplan_simulation
            simulation.prop(settings, "second")
            simulation.label(text=f"Расчёт до {result.final_second} с")
            if preview is None:
                simulation.label(text="Меняйте «Время» для просмотра",icon="TIME")
            for line in detector_lines(result):
                simulation.label(text=line)
            if result.wait_for_alarm and result.alarm_time is None:
                simulation.label(text="Сигнала не было. Люди остались на местах.")
            if result.people:
                simulation.prop(settings, "person")
            if settings.person <= len(result.people):
                name, number, successes = result.people[settings.person - 1]
                simulation.label(text=f"{name} · человек {number}")
                simulation.label(text=f"Успешная эвакуация: {successes / TRIALS:.0%}")
                simulation.label(text=f"Не дошёл: {TRIALS - successes} из {TRIALS} прогонов")
            simulation.label(text="Полный отчёт — в редакторе текста")
            simulation.label(text="Огонь — красный. Дым остаётся после тушения.")

        key = context.scene.as_pointer()
        graph = _walk_summaries.get(key)
        if graph is not None:
            results = layout.box()
            preview = _walkthroughs.get(key)
            elapsed = preview_elapsed(key) if preview else graph.duration
            reached = graph.arrived_at(elapsed)
            waiting = graph.total - graph.reached
            results.label(text=f"Дошли до выхода: {reached}/{graph.total}")
            if getattr(graph,"breathing",None):
                down = sum(b.down is not None and b.down<=elapsed for b in graph.breathing.values())
                saved = sum(j.delivered and j.end<=elapsed for j in graph.carries)
                carried = sum(j.pickup<=elapsed<j.end for j in graph.carries)
                results.label(text=f"Без сознания вне зоны: {down-saved} чел.",
                              icon="ERROR" if down>saved else "INFO")
                if graph.carries:
                    results.label(text=f"Переносят: {carried} · Доставлены: {saved}")
            if preview and key in _live_fires:
                results.label(text=f"Время пожара: {_live_fires[key][1] + elapsed:.1f} с")
            if preview and key in _building_fires:
                results.label(text=f"Пожар по этажам: {_building_fires[key][1] + elapsed:.1f} с")
                paused = 0
                for path, costs, speed, delay, _, actor, destination, count in preview[1]:
                    i = bisect_right(costs, (elapsed-delay)*speed)
                    if destination and 0 < i < len(path) and path[i] == path[i-1]:
                        event = tool_at(_rescue_events.get(key, {}).get(actor, {}), elapsed)
                        if not any(start <= elapsed < end for start, end in event.get("actions", ())):
                            paused += count
                if paused:
                    results.label(text=f"Ждут освобождения прохода: {paused} чел.")
            for actor, event in _rescue_events.get(key, {}).items():
                event = tool_at(event, elapsed)
                if any(start <= elapsed < end for start, end in event.get("actions", ())):
                    state = "Тушит проход"
                elif elapsed >= event.get("release", float("inf")) and not event["cells"]:
                    state = "Проход свободен"
                elif elapsed >= event["finish"]:
                    state = "Участок потушен"
                elif event.get("hose"):
                    state = "Рукав взят" if elapsed >= event["pickup"] else "Идёт к крану"
                else:
                    state = "Огнетушитель взят" if elapsed >= event["pickup"] else "Идёт за огнетушителем"
                if event.get("previous") and elapsed < event["pickup"]:
                    state = "Идёт к крану" if event.get("hose") else "Идёт за другим огнетушителем"
                if elapsed >= event.get("interrupted",float("inf")):
                    state = "Без сознания · тушение прекращено"
                elif "charges" in event and elapsed >= event["pickup"]:
                    spent = (sum(end <= elapsed for _, end in event["actions"])
                             if "actions" in event else int(elapsed >= event["finish"]))
                    left = event["charges"] - spent
                    state = f"{state} · Осталось подач: {left}" if left else "Огнетушитель пуст"
                results.label(text=f"{actor} · {state}")
            results.progress(type="BAR", factor=reached / graph.total if graph.total else 0,
                             text=f"{elapsed:.1f} с · {reached} чел.")
            if waiting:
                results.label(text=f"Не завершат эвакуацию: {waiting} чел.")
            for time, reached in graph.samples():
                if time > elapsed:
                    break
                results.progress(type="BAR", factor=reached / graph.total, text=f"{time:.1f} с · {reached} чел.")
            for name, count in graph.exits_at(elapsed).items():
                results.label(text=f"{name} · {count} чел.")

        history = None
        if key in _walkthroughs and key in _building_fires:
            building, offset = _building_fires[key]
            history = building[0]
            second = offset + preview_elapsed(key)
        elif key in _walkthroughs and key in _live_fires:
            history, offset = _live_fires[key]
            second = offset + preview_elapsed(key)
        elif data:
            history = data[0]
            second = context.scene.evacplan_simulation.second
        if history and getattr(history,"flow",None):
            burning=sum(history.burning(cell,second) for cell in history.fire)
            simulation.label(text=f"Горит ячеек · {burning} из {len(history.fire)} за весь расчёт")
            flow=history.flow
            if flow.glass.panes:
                panes=flow.glass
                broken=sum(t<=second for t in panes.broken.values())
                simulation.label(text=f"Лопнуло стёкол · {broken} из {len(panes.panes)}")
                for a,t in sorted(panes.broken.items(),key=lambda row:row[1]):
                    if t<=second:
                        source="FDS" if a in panes.measured else "модель"
                        simulation.label(text=f"{panes.panes[a][0]} · {t:.1f} с · {source}")
            if flow.facade:
                if flow.facade.events:
                    simulation.label(text="Перенос огня по фасаду · время от начала")
                for start,end,a,b,_ in flow.facade.events:
                    simulation.label(text=f"Окна · этаж {a[0]+1} → {b[0]+1} · {end:.1f} с",icon="TIME")
                if cfg.window_fire and len(getattr(history,"levels",()))>1 and not flow.facade.links:
                    simulation.label(text="Нет подходящих пар открытых окон",icon="INFO")
            if flow.sources and all(k in flow.outside for k in flow.sources) and len(history.fire)==len(flow.sources):
                simulation.label(text="Уличный очаг без горючих соседей",icon="INFO")
            if flow.ignored:
                simulation.label(text="Очаг в безопасной зоне пропущен",icon="INFO")
        if history and history.sprinkler_times:
            water = layout.box()
            water.label(text="Орошение · синие клетки")
            for name, time in history.sprinkler_times.items():
                water.label(text=f"{name} · {time:g} с" if second >= time else f"{name} · ожидание",
                            icon="CHECKMARK" if second >= time else "TIME")

        comparison = layout.box()
        comparison.operator("evacplan.compare_exits")
        if key in _exit_comparisons:
            baseline, variants = _exit_comparisons[key]
            comparison.label(text=f"Текущий план: {baseline.reached}/{baseline.total} · {baseline.duration:.1f} с")
            for name, result in variants:
                comparison.label(text=f"{name}: {result.reached}/{result.total} · {result.duration:.1f} с")

        equipment = layout.box()
        equipment.label(text="Акустический опыт · бензин, размер 1, 30 см")
        equipment.prop(context.scene.evacplan_simulation, "acoustic_preset")
        settings = context.scene.evacplan_simulation
        equipment.prop(settings, "acoustic_method")
        for method, label in (("ensemble", "Ансамбль"), ("tree", "Дерево")):
            score = acoustic_score(settings.acoustic_preset, method)
            equipment.label(text=f"{label} · оценка тушения {score:.1%}",
                            icon="CHECKMARK" if settings.acoustic_method == method else "NONE")
        equipment.operator("evacplan.acoustic")
        equipment.operator("evacplan.check_equipment")
        pickup = _picked_equipment.get(key)
        if pickup is not None:
            tool_name, actor_name, ready, _ = pickup
            equipment.label(text=f"{actor_name} → {tool_name} с {ready} с")
            equipment.operator("evacplan.apply_equipment")
        if pickup is not None or _manual_actions.get(key):
            equipment.operator("evacplan.reset_equipment")
        for name, description in _equipment_checks.get(key, ()):
            equipment.label(text=name)
            equipment.label(text=description)

        active = context.active_object
        if active and active.type=="MESH" and active.evacplan_marker.kind=="NONE":
            box = layout.box()
            box.label(text=active.name)
            box.prop(active.evacplan_marker,"surface")
            box.prop(active.evacplan_marker,"floor_area")
            box.prop(active.evacplan_marker,"opening")
            if glass.is_pane(active) and not active.evacplan_marker.is_open:
                box.prop(active.evacplan_marker,"breakable_glass")
            if active.evacplan_marker.opening=="DOOR":
                box.prop(active.evacplan_marker,"auto_door")
            if active.evacplan_marker.opening=="SOLID":
                box.prop(active.evacplan_marker,"collapse_after")
            if active.evacplan_marker.opening!="SOLID":
                box.prop(active.evacplan_marker,"is_open")
            if active.evacplan_marker.opening=="VENT":
                box.prop(active.evacplan_marker,"duct")
                if active.evacplan_marker.is_open:
                    box.prop(active.evacplan_marker,"flow")
                    box.prop(active.evacplan_marker,"fan_face")
                    box.label(text="+ вытяжка · − приток")
        if active is None or active.evacplan_marker.kind == "NONE":
            return
        marker = active.evacplan_marker
        properties = layout.box()
        properties.label(text="Человек" if marker.kind == "PERSON" else MARKERS[marker.kind][0])
        properties.prop(active, "name", text="Название")
        if marker.kind in PEOPLE_KINDS:
            properties.prop(marker,"role")
            properties.prop(marker,"stress")
            if marker.kind == "PERSON":
                properties.prop(marker, "person_height")
            else:
                properties.prop(marker, "occupants")
            if marker.kind == "WORKPLACE":
                properties.prop(marker, "room_name")
                properties.prop(marker, "workplace_capacity")
                if marker.occupants > marker.workplace_capacity:
                    properties.label(text=f"В расчёте: {occupant_count(marker)} чел.")
            properties.prop(marker, "walking_speed")
            properties.prop(marker, "reaction_delay")
        elif marker.kind in EXIT_KINDS:
            properties.prop(marker, "exit_blocked")
            properties.prop(marker, "exit_width")
            properties.prop(active, "scale", index=1, text="Масштаб глубины")
            properties.prop(active, "scale", index=2, text="Масштаб высоты")
            if marker.kind == "WINDOW_EXIT":
                properties.label(text="Метка на нижней кромке открытого окна")
                properties.label(text="Локальная ось −Y смотрит наружу")
            elif marker.kind != "CANDIDATE":
                properties.prop(marker, "door_portal")
                if marker.door_portal:
                    properties.label(text="Центр метки в проёме, ось −Y наружу")
        elif marker.kind == "SAFE_ZONE":
            properties.prop(active, "scale", text="Размер зоны")
        elif marker.kind == "STAIR":
            properties.prop(marker, "stair_speed")
            properties.prop(marker, "exit_blocked", text="Лестница заблокирована")
        elif marker.kind in EQUIPMENT_KINDS:
            properties.prop(marker, "equipment_type")
            if marker.kind == "EXTINGUISHER":
                properties.prop(marker, "extinguisher_charges")
                if key in _manual_actions:
                    properties.label(text=f"Осталось подач: {charges_left(context.scene, active)}")
            if marker.kind != "FIRE_HOSE":
                properties.prop(marker, "equipment_range",
                                text="Радиус на плане (м)" if marker.kind == "SPRINKLER" else "Длина пути (м)")
            if marker.kind == "SPRINKLER":
                properties.prop(marker, "sprinkler_operating")
            else:
                properties.operator("evacplan.take_equipment")


CLASSES = (
    site_checks.Scenario, site_checks.EditScenario, site_checks.Measure,
    advanced.Probe,
    audit.Audit,audit.Apply,audit.Jobs,audit.Merge,audit.Ignitions,
    cad.Import,cad.Recognize,web_report.Web,
    engineering.Export,bim.ImportIFC,
    risk.Group,risk.Case,risk.Edit,risk.Export,
    publish.PDF,publish.Charts,publish.Video,
    playback.View,
    presets.Create,
    solver.Solve, solver.Manage,
    designer.Design, designer.Clear,
    review.LoadDevices, review.ExportHistory,
    EvacPlanMarker, EvacPlanSimulationSettings, EVACPLAN_OT_simulate,
    EVACPLAN_OT_add_marker, EVACPLAN_OT_walk, EVACPLAN_OT_pause_walk, EVACPLAN_OT_clear_walk,
    EVACPLAN_OT_compare_exits, EVACPLAN_OT_check_equipment, EVACPLAN_PT_scenario,
    EVACPLAN_OT_take_equipment, EVACPLAN_OT_apply_equipment, EVACPLAN_OT_acoustic, EVACPLAN_OT_reset_equipment,
    EVACPLAN_OT_hide_wall, EVACPLAN_OT_show_walls,
    EVACPLAN_OT_mark_stairs,
)


def register():
    global _exit_draw_handler,_hud_handler
    _hud_handler = bpy.types.SpaceView3D.draw_handler_add(playback.hud,(),"WINDOW","POST_PIXEL")
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Object.evacplan_marker = PointerProperty(type=EvacPlanMarker)
    bpy.types.Scene.evacplan_simulation = PointerProperty(type=EvacPlanSimulationSettings)
    bpy.types.Scene.ep_industrial = bpy.props.CollectionProperty(type=site_checks.Scenario)
    bpy.types.Scene.ep_cases = bpy.props.CollectionProperty(type=risk.Case)
    bpy.types.Scene.ep_index = IntProperty(min=0)
    bpy.app.handlers.load_post.append(upgrade_markers)
    bpy.app.handlers.load_post.append(clear_simulations)
    bpy.app.handlers.load_pre.append(stop_all_walkthroughs)
    bpy.app.handlers.save_pre.append(stop_all_walkthroughs)
    bpy.app.handlers.undo_pre.append(stop_all_walkthroughs)
    _exit_draw_handler = bpy.types.SpaceView3D.draw_handler_add(
        draw_exit_volumes, (), "WINDOW", "POST_VIEW",
    )
    if hasattr(bpy.data, "scenes"):
        upgrade_markers(None)


def unregister():
    global _exit_draw_handler
    bpy.types.SpaceView3D.draw_handler_remove(_hud_handler,"WINDOW")
    bpy.types.SpaceView3D.draw_handler_remove(_exit_draw_handler, "WINDOW")
    _exit_draw_handler = None
    bpy.app.handlers.load_post.remove(upgrade_markers)
    bpy.app.handlers.load_post.remove(clear_simulations)
    bpy.app.handlers.load_pre.remove(stop_all_walkthroughs)
    bpy.app.handlers.save_pre.remove(stop_all_walkthroughs)
    bpy.app.handlers.undo_pre.remove(stop_all_walkthroughs)
    clear_simulations(None)
    if bpy.app.timers.is_registered(redraw_walkthrough):
        bpy.app.timers.unregister(redraw_walkthrough)
    if bpy.app.timers.is_registered(solver.refresh):
        bpy.app.timers.unregister(solver.refresh)
    del bpy.types.Scene.evacplan_simulation
    del bpy.types.Scene.ep_industrial
    del bpy.types.Scene.ep_cases
    del bpy.types.Scene.ep_index
    del bpy.types.Object.evacplan_marker
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
