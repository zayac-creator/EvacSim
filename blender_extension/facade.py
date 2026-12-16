"""Teaching model. Wind acts on fuel outdoors and weakens inside openings.
Window links belong to the fire graph only, never to the evacuation mesh.
"""

from math import exp, sin, pi
from mathutils import Vector
from .simulation import distances


class Facade:
    def __init__(self, flow, windows, enabled):
        self.links = {}
        self.glass=flow.glass
        self.events = []
        self.wind = flow.wind
        self.unit = flow.unit
        self.points = flow.points
        self.exposure = {}
        if flow.speed and (flow.entries or flow.outside):
            # Walking distance from openings limits drafts behind partitions.
            openings = {a for a, _, _, _, _ in flow.entries if a not in self.glass.panes}
            for k, depth in distances(flow.air, openings).items():
                if depth * flow.size <= 6:
                    self.exposure[k] = 0.45 * exp(-depth * flow.size / 2.5)
            self.exposure.update(dict.fromkeys(flow.outside, 1.0))
        if not enabled or not windows:
            return
        levels = {k[0] for k in flow.points if isinstance(k, tuple) and len(k) == 3 and k[0] >= 0}
        for a, p, n, width in windows:
            if not isinstance(a, tuple) or len(a) != 3 or a[0] < 0 or a[0] + 1 not in levels:
                continue
            tangent = Vector((-n.y, n.x, 0))
            cross = self.wind.dot(tangent)
            outward = self.wind.dot(n)
            for b, q, m, w in windows:
                if b[0] != a[0] + 1 or n.dot(m) < 0.97:
                    continue
                delta = (q - p) * flow.unit
                if delta.z <= 0 or abs(delta.dot(n)) > 0.55:
                    continue
                # A crosswind bends the rising plume toward lateral openings.
                side = delta.dot(tangent)
                shift = 0.16 * delta.z * cross
                miss = abs(side - shift)
                reach = 0.5 * (width + w) + 0.15 * delta.z
                if miss > reach or max(0, outward) * delta.z * 0.10 > 1.7:
                    continue
                gain = 1 + 0.09 * max(0, -outward) + 0.08 * cross * side / max(1.0, delta.z)
                delay = (5 + 2.4 * delta.z + 3 * miss + 1.6 * max(0, outward)) / max(
                    0.55, min(2.5, gain)
                )
                # Render the transfer outside the wall, terminating at the sill.
                path = []
                for j in range(19):
                    u = j / 18
                    bow = n * (0.42 + 0.055 * max(0, outward)) + tangent * (0.14 * shift)
                    v = p.lerp(q, u) + bow * sin(pi * u) / flow.unit
                    if flow.excluded(v, 0.24):
                        break
                    path.append(v)
                if len(path) != 19:
                    continue
                key = (a, b)
                if key not in self.links or delay < self.links[key][0]:
                    self.links[key] = delay, path
                    if b not in flow.spread[a]:
                        flow.spread[a].append(b)

    def travel(self, a, b, base):
        link = self.links.get((a, b))
        if link:
            return link[0]
        exposure = max(self.exposure.get(a, 0), self.exposure.get(b, 0))
        if not exposure:
            return base
        delta = (self.points[b] - self.points[a]).normalized()
        along = self.wind.dot(delta) * exposure
        return base / max(0.45, min(2.6, 1 + 0.16 * along))

    def record(self, parents, fire, cleared):
        self.glass.finish(fire,cleared)
        self.events = []
        for (a, b), (delay, path) in self.links.items():
            if parents.get(b) == a:
                self.events.append((self.glass.departures[a,b], fire[b], a, b, path))
        self.events.sort(key=lambda e: e[1])
