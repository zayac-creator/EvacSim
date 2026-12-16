"""Any-angle walking over the fire grid. Only explicit links can change floors."""

from heapq import heappop, heappush
from math import inf, cos, sin, pi
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from .risk_times import pieces
from .dynamics import obscurity


def geometry(context):
    """Include evaluated furniture, thin partitions and hidden collision walls."""
    deps = context.evaluated_depsgraph_get()
    objects = set(context.visible_objects)
    hidden = context.scene.evacplan_simulation.hidden_walls
    if hidden:
        objects.update(o for o in hidden.objects if o.evacplan_marker.invisible_wall)
    verts, triangles = [], []
    for obj in objects:
        m = obj.evacplan_marker
        if (
            obj.type != "MESH"
            or (m.kind != "NONE" and not m.invisible_wall)
            or obj.get("evacplan_preview")
        ):
            continue
        if m.opening == "DOOR" and (m.is_open or m.auto_door):
            continue
        ev = obj.evaluated_get(deps)
        mesh = ev.data
        offset = len(verts)
        verts.extend(ev.matrix_world @ v.co for v in mesh.vertices)
        triangles.extend(tuple(offset + i for i in tri.vertices) for tri in mesh.loop_triangles)
    return BVHTree.FromPolygons(verts, triangles, all_triangles=True) if triangles else None


BOX = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]


class Router:
    def __init__(self, context, points, walk, unit, history, traffic, closed, fds):
        self.points, self.walk, self.unit = points, walk, unit
        self.history, self.traffic, self.closed, self.fds = history, traffic, closed, fds
        self.mesh = geometry(context)
        self.aliases, self.lines = {}, {}
        self.envelopes = {}

    def cell(self, key):
        return self.aliases.get(key, key)

    def clear(self, p, q, width=0.0, stairs=False):
        if self.mesh is None:
            return True
        d = q - p
        side = Vector((-d.y, d.x, 0)).normalized() * ((width / 2 if width else 0.18) / self.unit)
        verts = [
            v + side * s + Vector((0, 0, h / self.unit))
            for v in (p, q)
            for s in (-1, 1)
            for h in ((0.42 if stairs else 0.11), 1.62)
        ]
        return not self.mesh.overlap(BVHTree.FromPolygons(verts, BOX))

    def fits(self, a, b, width):
        """Swept strip plus round ends to keep the pair clear when turning."""
        if self.mesh is None:
            return True
        stairs = a[0] < 0 or b[0] < 0
        for node in (a, b):
            key = (node, width, stairs)
            if key not in self.envelopes:
                # Circumscribed polygon keeps the radius even between vertices.
                r = width / (2 * self.unit * cos(pi / 16))
                corners = [
                    self.points[node]
                    + Vector((r * cos(i * pi / 8), r * sin(i * pi / 8), h / self.unit))
                    for h in ((0.42 if stairs else 0.11), 1.62)
                    for i in range(16)
                ]
                faces = [(i, (i + 1) % 16, (i + 1) % 16 + 16, i + 16) for i in range(16)]
                faces.extend([tuple(range(16)), tuple(range(16, 32))])
                self.envelopes[key] = not self.mesh.overlap(BVHTree.FromPolygons(corners, faces))
            if not self.envelopes[key]:
                return False
        return self.clear(self.points[a], self.points[b], width, stairs)

    def line(self, a, b, width=0.0):
        # Cache geometry only. Hazard times and occupancy change between searches.
        key = (a, b, width)
        if key not in self.lines:
            p, q = self.points[a], self.points[b]
            cuts = ()
            clear = self.fits(a, b, width) if width else self.clear(p, q)
            if clear:
                scale = self.unit * 2
                cuts = tuple(
                    (lo, hi, (a[0], x, y)) for lo, hi, (x, y) in pieces(p.xy * scale, q.xy * scale)
                )
                if any(k not in self.points or k in self.closed for _, _, k in cuts):
                    cuts = ()
            self.lines[key] = cuts
        return self.lines[key]

    def waypoint(self, pos, k):
        if (self.points[k] - pos).length * self.unit < 1e-5:
            return k
        # These one-way starts are never inserted into the smoke or fire graph.
        v = (k[0], 10**9 + len(self.aliases), 0)
        self.aliases[v] = k
        self.points[v] = pos
        self.history.lookup[tuple(pos)] = k
        self.traffic.positions[v] = pos * self.unit
        self.traffic.buckets[v] = tuple(round(c * self.unit / 0.18) for c in pos)
        if self.fds and k in self.fds.owners:
            self.fds.owners[v] = self.fds.owners[k]
        self.walk[v] = [k] + [n for n in self.walk[k] if n[0] == k[0]]
        return v

    def expand(self, path, width=0.0):
        # Keep every traversed cell in the event queue, even on a long straight.
        route = path[:1]
        for a, b in zip(path, path[1:]):
            if a[0] >= 0 and a[0] == b[0]:
                for lo, hi, k in self.line(a, b, width):
                    if k not in (self.cell(a), b):
                        pos = self.points[a].lerp(self.points[b], (lo + hi) * 0.5)
                        route.append(self.waypoint(pos, k))
            route.append(b)
        return route

    def search(self, start, goals, now, speed, travel, forecast, avoid, width=0.0):
        pts, field, history = self.points, self.fds, self.history
        frame = field.index(now) if field else -1
        nearby = set()
        for origin, v, t0, t1 in self.traffic.active.values():
            if t1 > now:
                pos = origin + v * (now - t0)
                nearby.add((int(pos.x // 0.5), int(pos.y // 0.5), round(pos.z * 2)))
        weights = {}

        def weight(k):
            if k not in weights:
                pace = field.pace(k, frame) if field else 1.0
                if pace <= 0 or k in avoid or k in self.closed:
                    return None
                haze = obscurity(history, k, now)
                heat = any(history.burning(n, now) for n in self.walk[k])
                busy = k[0] >= 0 and (k[1], k[2], round(pts[k].z * self.unit * 2)) in nearby
                cost = 1 + 2.5*haze*haze + 5*heat + 1.6*busy
                if getattr(history,"follow",None) and k not in history.follow:
                    cost += .32
                weights[k] = (1 / pace,cost)
            return weights[k]

        def estimate(k):
            return min((pts[k] - pts[g]).length for g in goals) * self.unit / speed

        best, arrival, parent = {start: 0.0}, {start: now}, {}
        queue = [(estimate(start), 0.0, start)]
        done = set()
        while queue:
            _, cost, a = heappop(queue)
            if a in done or cost > best[a]:
                continue
            if a in goals:
                path = [a]
                while path[-1] != start:
                    path.append(parent[path[-1]])
                return self.expand(path[::-1], width)
            done.add(a)
            edges = self.walk[a]
            if width and a[0] >= 0 and a not in self.aliases:
                # The inside corner may fit a single walker but not the pair.
                # Evaluate the diagonal itself before rejecting the turn.
                diagonal = {
                    b
                    for n in edges
                    if n[0] == a[0]
                    and n not in self.closed
                    and n not in avoid
                    and not history.burning(n, now)
                    for b in self.walk[n]
                    if b[0] == a[0] and abs(b[1] - a[1]) == abs(b[2] - a[2]) == 1
                }
                edges = [*edges, *sorted(diagonal)]
            for b in edges:
                if b in done or b in avoid or b in self.closed:
                    continue
                floor = a[0] >= 0 and a[0] == b[0]
                prev = parent.get(a)
                # Theta* relaxes the edge from the parent's position too.
                # Compare both edges because a clear shortcut can still be smoky.
                origins = (prev, a) if floor and prev is not None and prev[0] == a[0] else (a,)
                for src in origins:
                    dt = travel(src, b, speed)
                    if best[src] + dt >= best.get(b, inf) - 1e-7:
                        continue
                    if width and not floor and not self.fits(src, b, width):
                        continue
                    cuts = self.line(src, b, width) if floor else ((0.0, 1.0, b),)
                    if not cuts:
                        continue
                    score, t = best[src], arrival[src]
                    for lo, hi, k in cuts:
                        w = weight(k)
                        leaving = k == self.cell(src) and k != b
                        if w is None:
                            if not leaving:
                                break
                            w = (1.0, 1.0)
                        step = dt * (hi - lo) * w[0]
                        t += step
                        if not leaving and history.burning(k, t if forecast else now):
                            break
                        score += step * w[1]
                    else:
                        if score < best.get(b, inf) - 1e-7:
                            best[b], arrival[b], parent[b] = score, t, src
                            heappush(queue, (score + estimate(b), score, b))
        return []
