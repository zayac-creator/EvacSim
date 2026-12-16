"""Illustrative outdoor plumes. Distances in metres, angles toward motion."""

from math import cos, sin, radians, exp, inf
from mathutils import Vector
from mathutils.kdtree import KDTree
from . import dynamics
from .simulation import distances
from .facade import Facade
from .glass import Glazing,is_pane


class Zone:
    def __init__(self, obj, unit):
        self.inv = obj.matrix_world.inverted_safe()
        self.pad = [self.inv[i].xyz.length / unit for i in range(3)]

    def contains(self, p, r=0.0):
        q = self.inv @ p
        return (
            abs(q.x) <= 0.50001 + r * self.pad[0]
            and abs(q.y) <= 0.50001 + r * self.pad[1]
            and -0.50001 - 0.15 * self.pad[2] <= q.z <= 0.50001 + 2.7 * self.pad[2]
        )


class Flow:
    def __init__(self, context, points, unit, air, spread, sources, size, blocked=(), fuel=()):
        self.points = points
        self.unit = unit
        self.size = size
        cfg = context.scene.evacplan_simulation
        self.glass=Glazing(cfg)
        objects = context.visible_objects
        self.zones = [Zone(o, unit) for o in objects if o.evacplan_marker.kind == "SAFE_ZONE"]
        self.safe = {k for k, p in points.items() if self.excluded(p, 0.71 * size)}
        self.outside = dynamics.outdoor_cells(context, points, unit)
        self.sources = [a for a in sources if a not in self.safe]
        self.ignored = len(sources) - len(self.sources)
        self.speed = cfg.wind_speed
        self.direction = cfg.wind_direction
        angle = radians(cfg.wind_direction)
        self.wind = Vector((cos(angle), sin(angle), 0)) * self.speed
        self.entries = []
        self.plumes = []
        self.facade = None
        windows = []
        self.strength = {}
        excluded = self.safe | self.outside

        def inside(graph):
            return {
                k: [] if k in excluded else [b for b in ns if b not in excluded]
                for k, ns in graph.items()
            }

        self.air = inside(air)
        self.spread = inside(spread)
        self.fuel = self.outside.intersection(fuel) - self.safe
        if self.fuel:
            for a, edges in spread.items():
                if a in self.safe:
                    continue
                for b in edges:
                    if b in self.fuel or (a in self.fuel and b not in excluded):
                        if a not in self.outside or a in self.fuel or a in self.sources:
                            self.spread[a].append(b)
        if not cfg.outdoor_enabled:
            return
        # A true opening in the geometry already connects two walking cells.
        # Keep each edge's gate, so automatic doors start emitting only when opened.
        for a, ns in air.items():
            if a in excluded:
                continue
            for b in ns:
                if b not in self.outside or b in self.safe:
                    continue
                p, q = points[a], points[b]
                normal = q - p
                normal.z = 0
                if normal.length < 1e-5:
                    continue
                self.entries.append((a, b, q.copy(), normal.normalized(), 1.7))
        # A window can face open air several floors above the nearest pavement.
        # Find its indoor side without requiring a walking node outside.
        for obj in objects:
            m = obj.evacplan_marker
            window = m.kind == "WINDOW_EXIT" and not m.exit_blocked
            pane=is_pane(obj)
            breakable=pane and not m.is_open and cfg.glass_break and m.breakable_glass
            if not (window or breakable or (m.opening in {"WINDOW", "DOOR"} and m.is_open)):
                continue
            center = (
                obj.matrix_world.translation.copy()
                if window
                else obj.matrix_world @ (sum((Vector(v) for v in obj.bound_box), Vector()) / 8)
            )
            axis = 1 if window else min(range(2), key=lambda i: obj.dimensions[i])
            normal = obj.matrix_world.to_quaternion() @ Vector((int(axis == 0), int(axis == 1), 0))
            normal.z = 0
            normal.normalize()
            near = []
            for a, p in points.items():
                if (
                    a in excluded
                    or a in blocked
                    or (isinstance(a, tuple) and len(a) == 3 and a[0] < 0)
                ):
                    continue
                delta = (center - p) * unit
                if not -0.1 <= delta.z <= 2.9 or delta.xy.length > 1.55:
                    continue
                if abs(delta.dot(normal)) < 0.04:
                    continue
                near.append((delta.xy.length, a, delta.dot(normal)))
            if not near:
                continue
            _, a, side = min(near)
            if side < 0:
                normal.negate()
            # Interior glazing is handled by the indoor air graph.
            if any(dot * side < 0 and dist < 1.1 for dist, _, dot in near):
                continue
            p = center + normal * (0.2 / unit)
            height = max(1.45, (center.z - points[a].z) * unit)
            p.z = points[a].z
            self.entries.append((a, None, p, normal, height))
            if window or pane:
                width = abs(obj.scale.x) if window else max(obj.dimensions.x, obj.dimensions.y)
                if breakable:
                    self.glass.add(a,obj,center,normal,width*unit,unit)
                windows.append((a, p + Vector((0, 0, height / unit)), normal, width * unit))
        self.facade = Facade(self, windows, cfg.window_fire)

    def excluded(self, p, r=0.0):
        return any(zone.contains(p, r) for zone in self.zones)

    def smoke(self, gates=None, step=None, fire=None):
        gates = gates or {}
        arrivals = {b: t for _, t, _, b, _ in self.facade.events} if self.facade else {}
        if step is None or arrivals:
            times = dynamics.smoke_times(
                self.air, self.points, self.sources, self.unit, gates, arrivals, step
            )
        else:
            times = {a: d * step for a, d in distances(self.air, self.sources).items()}
        self.plumes.clear()
        self.strength.clear()
        starts = []
        for a, b, p, n, h in self.entries:
            t = max(times.get(a, inf), gates.get((a, b), 0))
            if b is None and a in self.glass.panes:
                t=max(t,self.glass.broken.get(a,inf))
            if t < inf:
                starts.append((t + 0.4, p, n, h))
        for a in self.sources:
            if a in self.outside:
                starts.append((0.0, self.points[a], Vector((0, 0, 0)), 0.85))
        if fire:
            for a in sorted(self.fuel.intersection(fire)):
                starts.append((fire[a], self.points[a], Vector((0, 0, 0)), 0.85))
        # Stop traces from outdoor sources at the building envelope.
        indoor = [
            p
            for k, p in self.points.items()
            if k not in self.outside and (not isinstance(k, tuple) or len(k) == 2 or k[0] >= 0)
        ]
        walls = KDTree(max(1, len(indoor)))
        for i, p in enumerate(indoor):
            walls.insert(p, i)
        walls.balance()
        exterior = sorted(self.outside - self.safe)
        tree = KDTree(max(1, len(exterior)))
        for i, k in enumerate(exterior):
            tree.insert(self.points[k], i)
        tree.balance()
        for t, p, n, h in sorted(starts, key=lambda x: x[0]):
            if any((p - q[1]).length * self.unit < 0.76 for q in self.plumes):
                continue
            # Suppress the inward component at the facade. Preserve crosswind.
            v = self.wind - n * min(0.0, self.wind.dot(n))
            speed = v.length
            trail = []
            for j in range(65):
                age = j * 0.25 / (0.55 + speed)
                if age > 5:
                    break
                delta = v * age + n * (1.15 * (1 - exp(-age)))
                z = h + age * 0.42
                radius = 0.21 + 0.14 * age + 0.028 * delta.length
                at = p + delta / self.unit
                if self.excluded(at, radius):
                    break
                if (
                    indoor
                    and j
                    and any(
                        (q.xy - at.xy).length * self.unit < self.size * 0.52
                        and -0.1 <= (at.z + z / self.unit - q.z) * self.unit <= 2.9
                        for q, _, _ in walls.find_range(at, 3.2 / self.unit)
                    )
                ):
                    break
                strength = 0.48 * exp(-0.51 * age) / (1 + 0.19 * self.speed)
                trail.append((t + age, at, z, radius, strength))
                if strength < 0.025:
                    break
                sample = at + Vector((0, 0, (z - 1.5) / self.unit))
                for point, i, _ in (
                    tree.find_range(sample, (radius + 1.0) / self.unit) if exterior else ()
                ):
                    k = exterior[i]
                    d = (point - at) * self.unit
                    if (
                        abs(d.z - z + 1.5) > radius + 0.55
                        or d.xy.length > radius * 0.7 + self.size * 0.55
                    ):
                        continue
                    times[k] = min(times.get(k, inf), t + age)
                    self.strength[k] = max(self.strength.get(k, 0), strength)
            if trail:
                self.plumes.append((t, p, trail))
        return times

    def attach(self, result):
        result.flow = self
        result.outside = self.outside
        result.safe = self.safe

    def clouds(self, t):
        """Interpolate along each plume so scrubbing and playback agree."""
        for i, (start, origin, trail) in enumerate(self.plumes):
            elapsed = t - start
            if elapsed < 0 or len(trail) < 2:
                continue
            dt = trail[1][0] - start
            stride = 1.6
            offset = (elapsed / dt) % stride
            for j in range(len(trail)):
                index = j * stride + offset
                if index >= len(trail) - 1 or index * dt > elapsed:
                    break
                a = int(index)
                f = index - a
                _, p, h, r, d = trail[a]
                _, q, h2, r2, d2 = trail[a + 1]
                radius = r + (r2 - r) * f
                phase = i * 2.7 + j * 0.64 + t * 0.85
                center = (
                    p.lerp(q, f)
                    + Vector(
                        (
                            0.12 * radius * sin(phase),
                            0.12 * radius * cos(phase),
                            h + (h2 - h) * f + 0.18 * radius * sin(phase),
                        )
                    )
                    / self.unit
                )
                if not self.excluded(center, radius):
                    yield (
                        origin,
                        center,
                        radius,
                        (d + (d2 - d) * f) * min(1.0, (len(trail) - index) / 4),
                    )
