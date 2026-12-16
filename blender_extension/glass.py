"""Scenario glazing. The temperature proxy is not a material failure criterion."""

from math import inf, log
from mathutils import Vector


def is_pane(obj):
    m = obj.evacplan_marker
    return (
        obj.type == "MESH"
        and m.kind == "NONE"
        and (
            m.opening == "WINDOW"
            or (m.opening == "SOLID" and obj.name.casefold().startswith(("стекло", "glass pane")))
        )
    )


def heating_time(limit, peak):
    # Illustrative exponential heating from 20 C under sustained exposure.
    return -12 * log((peak - limit) / (peak - 20)) if 20 < limit < peak else inf


class Glazing:
    def __init__(self, cfg):
        self.limit = cfg.glass_temperature
        self.panes = {}
        self.measured = {}
        self.broken = {}
        self.departures = {}
        self.incoming = {}

    def add(self, a, obj, center, normal, width, unit):
        tangent = Vector((-normal.y, normal.x, 0))
        self.panes[a] = (obj.name, center.copy(), tangent, width, abs(obj.dimensions.z) * unit)

    def bind(self, field):
        self.measured.clear()
        if field is None:
            return
        for a in self.panes:
            owner = field.owners.get(a)
            if owner is None:
                continue
            col = field.columns[owner].get("TEMPERATURE")
            if col is None:
                continue
            self.measured[a] = next(
                (t for t, row in zip(field.times, field.samples) if row[col] >= self.limit), inf
            )

    def reset(self):
        self.broken = {a: t for a, t in self.measured.items() if t < inf}
        self.departures.clear()
        self.incoming.clear()

    def opening(self, a, ignition):
        if a not in self.panes:
            return ignition
        return self.measured.get(
            a, min(self.broken.get(a, inf), ignition + heating_time(self.limit, 540.0))
        )

    def transfer(self, a, b, now, delay):
        # Heat reaches the outside of a receiving pane before the room ignites.
        start = max(now, self.opening(a, now))
        self.departures[a, b] = start
        arrival = start + delay
        if b in self.panes:
            failure = self.measured.get(b, start + 0.65 * delay + heating_time(self.limit, 390.0))
            self.incoming[a, b] = failure
            arrival = max(arrival, failure)
        return arrival

    def finish(self, fire, cleared):
        for a in self.panes:
            if a not in fire or a in self.measured:
                continue
            t = self.opening(a, fire[a])
            if t < cleared.get(a, inf):
                self.broken[a] = t
        for (a, b), t in self.incoming.items():
            if t < cleared.get(a, inf) and t < self.broken.get(b, inf):
                self.broken[b] = t

    def fragments(self, now, unit):
        # Split a pane into triangles and let the pieces fall ballistically.
        for a, when in self.broken.items():
            age = now - when
            if not 0 <= age < 1.25:
                continue
            name, center, side, w, h = self.panes[a]
            normal = Vector((side.y, -side.x, 0))
            for i in range(5):
                for j in range(4):
                    for k in (0, 1):
                        seed = (i * 19 + j * 13 + k * 7) % 23
                        x = (i + 0.5) / 5 - 0.5
                        z = (j + 0.5) / 4 - 0.5
                        fall = 4.905 * age**2
                        if fall > h * (z + 0.55):
                            continue
                        mid = (
                            center
                            + (
                                side * (x * w + age * x * 0.52)
                                + normal * age * (0.1 + 0.018 * seed)
                                + Vector((0, 0, z * h - fall))
                            )
                            / unit
                        )
                        sign = 1 if k else -1
                        dx = side * (sign * 0.09 * w / unit)
                        dz = Vector((0, 0, sign * 0.112 * h / unit)) + normal * (
                            age * (seed - 11) * 0.013 / unit
                        )
                        yield mid - dx - dz, mid + dx - dz, mid - dx + dz
