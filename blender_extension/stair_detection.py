# SPDX-License-Identifier: GPL-3.0-or-later

from collections import defaultdict
from dataclasses import dataclass
from math import floor

from mathutils import Vector


@dataclass
class Tread:
    center: Vector
    corners: tuple


def mesh_treads(obj, depsgraph, unit):
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.data
    matrix = evaluated.matrix_world
    normal_matrix = matrix.to_3x3().inverted_safe().transposed()
    faces = {}
    edges = defaultdict(list)
    for polygon in mesh.polygons:
        normal = normal_matrix @ polygon.normal
        if not normal.length or normal.normalized().z < 0.99:
            continue
        faces[polygon.index] = tuple(polygon.vertices)
        for edge in polygon.edge_keys:
            edges[tuple(sorted(edge))].append(polygon.index)

    vertices = {}
    while faces:
        first, indices = faces.popitem()
        pending = [indices]
        component = set(indices)
        while pending:
            indices = pending.pop()
            for index, start in enumerate(indices):
                edge = tuple(sorted((start, indices[(index + 1) % len(indices)])))
                for adjacent in edges.pop(edge, ()):
                    if adjacent != first and adjacent in faces:
                        added = faces.pop(adjacent)
                        pending.append(added)
                        component.update(added)
        for index in component:
            if index not in vertices:
                vertices[index] = matrix @ mesh.vertices[index].co
        corners = tuple(vertices[index] for index in component)
        if (max(point.z for point in corners) - min(point.z for point in corners)) * unit > 0.025:
            continue
        low_x, high_x = min(point.x for point in corners), max(point.x for point in corners)
        low_y, high_y = min(point.y for point in corners), max(point.y for point in corners)
        if max(high_x - low_x, high_y - low_y) * unit > 3.2:
            continue
        center = Vector(((low_x + high_x) / 2, (low_y + high_y) / 2,
                         sum(point.z for point in corners) / len(corners)))
        yield Tread(center, corners)


def find_tread_runs(treads, unit):
    bins = defaultdict(list)

    def bucket(point):
        return tuple(floor(value * unit / 0.6) for value in point)

    for index, tread in enumerate(treads):
        bins[bucket(tread.center)].append(index)

    def nearby(point):
        x, y, z = bucket(point)
        for i in range(x - 1, x + 2):
            for j in range(y - 1, y + 2):
                for k in range(z - 1, z + 2):
                    yield from bins.get((i, j, k), ())

    def fits(index, direction, run):
        points = treads[index].corners
        side = Vector((-direction.y, direction.x, 0))
        along = [point.dot(direction) for point in points]
        across = [point.dot(side) for point in points]
        depth = max(along) - min(along)
        width = (max(across) - min(across)) * unit
        return 0.45 * run <= depth <= 1.8 * run and 0.45 <= width <= 3.2

    def next_tread(target, direction, run):
        return min(
            (index for index in nearby(target)
             if (treads[index].center - target).length * unit <= 0.07 and fits(index, direction, run)),
            key=lambda index: (treads[index].center - target).length_squared, default=None,
        )

    candidates = []
    for first, tread in enumerate(treads):
        for second in nearby(tread.center):
            step = treads[second].center - tread.center
            horizontal = Vector((step.x, step.y, 0))
            run = horizontal.length
            if not (0.08 <= step.z * unit <= 0.28 and 0.12 <= run * unit <= 0.55):
                continue
            direction = horizontal.normalized()
            if not fits(first, direction, run) or not fits(second, direction, run):
                continue
            if next_tread(tread.center - step, direction, run) is not None:
                continue
            indices = [first, second]
            while True:
                following = next_tread(treads[indices[-1]].center + step, direction, run)
                if following is None or treads[following].center.z <= treads[indices[-1]].center.z:
                    break
                indices.append(following)
            if len(indices) >= 4:
                candidates.append(indices)
    used = set()
    for indices in sorted(candidates, key=len, reverse=True):
        if any(index in used for index in indices):
            continue
        used.update(indices)
        yield [treads[index].center for index in indices]
