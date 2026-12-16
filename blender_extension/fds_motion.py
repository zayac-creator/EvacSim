"""Spatially bounded coupling of FDS point observations to the walking graph."""

import re
from bisect import bisect_right
from heapq import heappop, heappush
from math import isfinite
from pathlib import Path

from mathutils import Vector
from mathutils.kdtree import KDTree

# Indexed by scene just like review.devices. A CSV without a location is display-only.
locations = {}
_HEIGHT = 1.5
_RANGE = 2.25
GASES = {
    "CARBON MONOXIDE": "CO",
    "CARBON DIOXIDE": "CO2",
    "OXYGEN": "O2",
    "HYDROGEN CHLORIDE": "HCl",
}
LIMITS = (("CO", 0.00116, 1), ("CO2", 0.11, 1), ("O2", 0.226, -1), ("HCl", 0.000023, 1))


def add_probes(context, unit, probes, snap, free):
    """Cover walking surfaces, including stair treads, at approximate head height."""
    from . import building_fire, scene_stairs

    stairs = scene_stairs(context, unit)
    level = None if stairs else context.scene.cursor.location.z
    points, walk = building_fire.run(
        context, stairs, unit, 0, {}, design_level=level, probes_only=True
    )
    covered = set()
    seen = set(probes)
    anchors = {}
    # Give stairs priority. Keep the output in a single DEVC file for typical scenes.
    for node in sorted(points):
        if node in covered or len(seen) >= 400:
            continue
        p = points[node]
        xyz = (snap(p.x), snap(p.y), int((p.z * unit + 1.7) // 0.25))
        if not free(xyz):
            continue
        if xyz not in seen:
            probes.append(xyz)
            seen.add(xyz)
        anchors[xyz] = tuple(round(v * unit, 4) for v in p)
        queue = [(0.0, node)]
        visited = set()
        while queue:
            d, a = heappop(queue)
            if a in visited:
                continue
            visited.add(a)
            for b in walk[a]:
                length = d + (points[a] - points[b]).length * unit
                if b not in visited and length <= 1.75:
                    heappush(queue, (length, b))
        covered.update(visited)
    return anchors


def device_locations(path, labels, scene):
    """Read point DEVC records by ID. Never infer positions from column order."""
    from . import meters_per_unit

    path = Path(path)
    stem = re.sub(r"_devc$", "", path.stem, flags=re.I)
    fds = path.with_name(stem + ".fds")
    records = {}
    if fds.is_file():
        source = fds.read_text(encoding="utf-8-sig", errors="replace")
        uncommented = re.sub(r"![^\n]*", "", source)
        for record in re.findall(r"&DEVC\b(.*?)/", uncommented, re.I | re.S):
            fields = {}
            for name in ("ID", "QUANTITY", "SPEC_ID"):
                match = re.search(r"\b" + name + r"""\s*=\s*['"]([^'"]+)['"]""", record, re.I)
                if match:
                    fields[name] = match.group(1).strip()
            xyz = re.search(
                r"\bXYZ\s*=\s*([+\-0-9.eEdD]+)\s*,\s*([+\-0-9.eEdD]+)\s*,\s*([+\-0-9.eEdD]+)",
                record,
                re.I,
            )
            if not xyz or "ID" not in fields or "QUANTITY" not in fields:
                continue
            try:
                pos = [float(v.lower().replace("d", "e")) for v in xyz.groups()]
            except ValueError:
                continue
            if all(map(isfinite, pos)):
                pos[2] -= _HEIGHT
                quantity = fields["QUANTITY"].upper()
                if quantity == "DENSITY":
                    quantity = GASES.get(fields.get("SPEC_ID", "").upper())
                records[fields["ID"]] = (quantity, tuple(pos))
        # Optional comments written by EvacSim preserve the precise walking surface.
        for line in source.splitlines():
            if line.startswith("! EVACPLAN_POINT "):
                items = line.split()
                if len(items) == 6:
                    try:
                        point = tuple(map(float, items[3:]))
                    except ValueError:
                        continue
                    for code in ("T", "V", "C", "D", "O", "F"):
                        name = code + items[2]
                        if name in records and all(map(isfinite, point)):
                            records[name] = (records[name][0], point)
    channels = {}
    for i, (name, unit) in enumerate(labels):
        name = name.strip()
        unit = unit.strip().lower()
        kind = {"c": "TEMPERATURE", "°c": "TEMPERATURE", "m": "VISIBILITY"}.get(unit)
        if name in records:
            quantity, point = records[name]
            if unit in ("kg/m3", "kg/m³") and quantity in GASES.values():
                kind = quantity
            if quantity == "FED" and unit in ("", "1", "-"):
                kind = "FED"
            if not kind or quantity != kind:
                continue
        else:
            if not kind:
                continue
            # Explicitly named detector objects can locate a stand-alone CSV.
            obj = scene.objects.get(name)
            if not obj or obj.evacplan_marker.kind != "DETECTOR":
                continue
            p = obj.matrix_world.translation * meters_per_unit(scene)
            point = (p.x, p.y, p.z - _HEIGHT)
        channels.setdefault(point, {})[kind] = i
    return channels


def bind(points, walk, unit, channels, clear):
    """Propagate along walkable links, never directly through walls or slabs."""
    tree = KDTree(len(points))
    keys = list(points)
    for i, k in enumerate(keys):
        tree.insert(points[k] * unit, i)
    tree.balance()
    owners = {}
    queue = []
    sensors = list(channels)
    for i, coords in enumerate(sensors):
        foot = Vector(coords)
        for _, index, d in tree.find_n(foot, min(len(keys), 10)):
            k = keys[index]
            delta = foot - points[k] * unit
            if d <= 1.05 and abs(delta.z) <= 0.74 and clear(foot / unit, points[k]):
                heappush(queue, (d, i, k))
                break
    while queue:
        d, i, k = heappop(queue)
        if k in owners:
            continue
        owners[k] = i
        for b in walk[k]:
            length = d + (points[b] - points[k]).length * unit
            if b not in owners and length <= _RANGE:
                heappush(queue, (length, i, b))
    return owners


def factor(temp, vis, hot, blind):
    """Dimensionless teaching response. Zero forbids entry, not escape."""
    if (temp is not None and temp >= hot) or (vis is not None and vis <= blind):
        return 0.0
    heat = max(0.0, (temp - 25.0) / (hot - 25.0)) if temp is not None else 0.0
    smoke = max(0.0, (15.0 - vis) / (15.0 - blind)) if vis is not None else 0.0
    return max(0.18, (1.0 - 0.6 * heat) * (1.0 - 0.7 * smoke))


class Field:
    def __init__(self, data, channels, owners, hot, blind):
        _, self.times, samples = data
        self.owners = owners
        self.columns = list(channels.values())
        self.samples = samples
        self.hot, self.blind = hot, blind
        self.frames = []
        self.reopened = []
        self.improvements = []
        self.turns = {}
        self.slow = set()
        used = set(owners.values())
        previous = None
        improvement = -1
        for t, row in zip(self.times, samples):
            factors = {}
            for i in used:
                gas_block = any(
                    name in self.columns[i] and sign * (row[self.columns[i][name]] - limit) >= 0
                    for name, limit, sign in LIMITS
                )
                factors[i] = 0.0 if gas_block else factor(*self.values(i, row), hot, blind)
            self.frames.append(factors)
            # Ignore tiny numerical noise for rerouting, not for speed.
            state = tuple(round(factors[i] * 10) for i in used)
            if previous and state != previous:
                if any(old < new for old, new in zip(previous, state)):
                    improvement = len(self.frames) - 1
                if any(not old and new for old, new in zip(previous, state)):
                    self.reopened.append(t)
            previous = state
            self.improvements.append(improvement)

    def values(self, i, row):
        cols = self.columns[i]
        return tuple(row[cols[k]] if k in cols else None for k in ("TEMPERATURE", "VISIBILITY"))

    def index(self, t):
        return bisect_right(self.times, t) - 1

    def readings(self, k, t):
        i = self.index(t)
        if i < 0 or k not in self.owners:
            return None, None
        return self.values(self.owners[k], self.samples[i])

    def pace(self, k, i):
        return self.frames[i].get(self.owners.get(k), 1.0) if i >= 0 else 1.0

    def motion(self, a, b, i):
        return min(max(0.18, self.pace(a, i)), self.pace(b, i))

    def needs_search(self, route, previous, current):
        if current <= previous:
            return False
        # A newly cheaper alternative could be anywhere. Deterioration only
        # matters on the current route, even in a building with many sensors.
        return self.improvements[current] > previous or any(
            round(self.pace(k, current) * 10) < round(self.pace(k, previous) * 10)
            for k in route
            if k in self.owners
        )

    def gas_cells(self, points, unit, t, gas):
        i = self.index(t)
        if i < 0 or t > self.times[-1]:
            return {}
        limit, sign = next((v, s) for name, v, s in LIMITS if name == gas)
        colors = {}
        for owner, cols in enumerate(self.columns):
            col = cols.get(gas)
            if col is None:
                continue
            start = self.samples[0][col]
            value = self.samples[i][col]
            colors[owner] = (
                3
                if sign * (value - limit) >= 0
                else 2
                if sign * (value - start) > 0.01 * abs(limit - start)
                else 1
            )
        return {
            (points[k].x * unit - 0.25, points[k].y * unit - 0.25, points[k].z * unit): colors[
                owner
            ]
            for k, owner in self.owners.items()
            if owner in colors
        }

    def map_cells(self, points, unit, t):
        i = self.index(t)
        cells = {}
        if i >= 0:
            for k, owner in self.owners.items():
                x, y, z = points[k] * unit
                pace = self.frames[i][owner]
                cells[x - 0.25, y - 0.25, z] = 3 if not pace else 2 if pace < 0.999 else 1
        return cells

    def traversal(self, a, b, start, duration):
        """Integrate a step over sample intervals. A closure interrupts the step."""
        now = start
        i = self.index(start)
        while True:
            pace = self.motion(a, b, i)
            if not pace:
                return now - start, now
            if i + 1 == len(self.times) or now + duration / pace < self.times[i + 1]:
                return now - start + duration / pace, None
            i += 1
            duration = max(0.0, duration - (self.times[i] - now) * pace)
            now = self.times[i]


def build(context, points, walk, unit):
    from . import clear_walk_segment, review

    scene = context.scene
    cfg = scene.evacplan_simulation
    key = scene.as_pointer()
    channels = locations.get(key)
    if not channels or not points:
        return None
    deps = context.evaluated_depsgraph_get()
    owners = bind(
        points,
        walk,
        unit,
        channels,
        lambda a, b: clear_walk_segment(scene, deps, a, b, unit, heights=(0.65, 1.25)),
    )
    if not owners:
        return None
    field = Field(review.devices[key], channels, owners, cfg.fds_heat, cfg.fds_visibility)
    field.node_count = len(points)
    return field
