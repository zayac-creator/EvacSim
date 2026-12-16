"""Teaching approximations. All factors below are scenario controls, not safety limits."""

from heapq import heappush, heappop

from mathutils import Vector

from .designer import bounds

SPEED = {"CUSTOM": 1.0, "STAFF": 1.0, "VISITOR": 0.88, "LIMITED": 0.52, "HELPER": 1.0}
DELAY = {"CUSTOM": 0.0, "STAFF": 0.0, "VISITOR": 2.0, "LIMITED": 1.0, "HELPER": 0.0}
MATERIAL = {"DEFAULT": 1.0, "WOOD": 0.65, "FABRIC": 0.48, "MINERAL": 1.8,"PLASTIC":.55,"FURNITURE":.6}


def outdoor_cells(context, points, unit):
    """Classify office floors in slab-local coordinates, including external stair nodes."""
    if not context.scene.evacplan_simulation.outdoor_enabled:
        return set()
    slabs = []
    streets = []
    for obj in context.visible_objects:
        if obj.type != "MESH" or obj.evacplan_marker.kind != "NONE" or obj.get("evacplan_preview"):
            continue
        mode = obj.evacplan_marker.floor_area
        if mode == "AUTO":
            if not obj.name.casefold().startswith(("плита этажа", "floor slab")):
                continue
            mode = "INDOOR"
        z = bounds(obj)[2][1]
        inv = obj.matrix_world.inverted_safe()
        xy = [
            (min(p[i] for p in obj.bound_box), max(p[i] for p in obj.bound_box)) for i in range(2)
        ]
        (streets if mode == "OUTDOOR" else slabs).append((z, inv, xy))
    if not slabs and not streets:
        return set()

    def covers(region, p):
        q = region[1] @ p
        return all(lo - 1e-5 <= q[i] <= hi + 1e-5 for i, (lo, hi) in enumerate(region[2]))

    outside = set()
    for k, p in points.items():
        if any(abs(r[0] - p.z) * unit < 0.2 and covers(r, p) for r in streets):
            outside.add(k)
            continue
        candidates = [r for r in slabs if abs(r[0] - p.z) * unit < 0.2]
        if not candidates and k[0] < 0 and len(k) == 3:
            # Intermediate stair treads lie above the lower floor.
            lower = max((r[0] for r in slabs if r[0] <= p.z), default=None)
            if lower is not None and (p.z - lower) * unit < 6:
                candidates = [r for r in slabs if abs(r[0] - lower) * unit < 0.2]
        if candidates and not any(covers(r, p) for r in candidates):
            outside.add(k)
    return outside




def environment(objects, points, neighbors, closed, unit, fuel=None):
    smoke = {
        k: [v for v in ns if v not in closed] if k not in closed else []
        for k, ns in neighbors.items()
    }
    fire = {k: list(ns) for k, ns in smoke.items()}
    factors = {}
    ducts = {}
    for obj in objects:
        if obj.type != "MESH":
            continue
        m = obj.evacplan_marker
        if m.surface == "DEFAULT" and m.opening == "SOLID":
            continue
        box = bounds(obj)
        if m.surface != "DEFAULT" and m.kind == "NONE":
            # Affect the local floor under furniture and the cells beside walls.
            for k, p in points.items():
                if (
                    box[0][0] - 0.36 / unit <= p.x <= box[0][1] + 0.36 / unit
                    and box[1][0] - 0.36 / unit <= p.y <= box[1][1] + 0.36 / unit
                    and box[2][0] - 1.2 / unit <= p.z <= box[2][1] + 0.15 / unit
                ):
                    factors[k] = MATERIAL[m.surface]
                    if fuel is not None and m.surface in {"WOOD","PLASTIC","FABRIC","FURNITURE"}:
                        fuel.add(k)
        if m.opening not in ("VENT", "WINDOW") or not m.is_open:
            continue
        center = Vector([(a + b) / 2 for a, b in box])
        axis = min(range(2), key=lambda i: box[i][1] - box[i][0])
        center.z -= min(1.3 / unit, (box[2][1] - box[2][0]) / 2)
        ends = []
        for sign in (-1, 1):
            target = center.copy()
            target[axis] += sign * ((box[axis][1] - box[axis][0]) / 2 + 0.42 / unit)
            options = [
                k
                for k, p in points.items()
                if sign * (p[axis] - center[axis]) > 0
                and (p.xy - target.xy).length * unit < 0.72
                and -0.3 <= (center.z - p.z) * unit <= 2.8
            ]
            if options:
                ends.append(min(options, key=lambda k: (points[k] - target).length))
        if m.opening == "VENT" and m.duct.strip():
            ducts.setdefault(m.duct.strip(), []).extend(ends)
        if len(ends) == 2:
            a, b = ends
            smoke[a].append(b)
            smoke[b].append(a)
    for ends in ducts.values():
        for a in ends:
            smoke[a].extend(b for b in ends if b != a)
    return smoke, fire, {k: 3 * factors.get(k, 1.0) for k in points}


def smoke_times(graph, points, sources, unit,gates=None,arrivals=None,fixed_step=None):
    times = dict.fromkeys(sources, 0.0)
    for k,t in (arrivals or {}).items():
        times[k]=min(times.get(k,float("inf")),t)
    q = []
    for node,t in times.items():
        heappush(q, (t, node))
    while q:
        t, k = heappop(q)
        if times[k] != t:
            continue
        for b in graph[k]:
            delta = (points[b] - points[k]) * unit
            step = max(0.25, delta.length * 2) * (
                0.6 if delta.z > 0.08 else 1.4 if delta.z < -0.08 else 1.0
            )
            if fixed_step is not None:step=fixed_step
            depart=max(t,gates.get((k,b),0)) if gates else t
            if depart + step < times.get(b, float("inf")):
                times[b] = depart + step
                heappush(q, (depart + step, b))
    return times


def obscurity(history, key, t,height=1.6):
    """Relative smoke load for the preview. Prefer local visibility measurements."""
    field = getattr(history, "fds", None)
    vis = field.readings(key, t)[1] if field else None
    if vis is not None:
        return min(1., max(0., 1 - vis / 15))
    age = t - history.smoke.get(key, float("inf"))
    if getattr(history,"layered",False):
        age-=max(0.,1.6-height)*6
    if age < 0:
        return 0.
    if key in getattr(history,"outside",()):
        flow=getattr(history,"flow",None)
        strength=flow.strength.get(key,.25) if flow else .25
        return strength/(1+age*(.12+.05*(flow.speed if flow else 0)))
    # Illustrative build-up and gradual clearing after local suppression.
    cleared = history.cleared.get(key, float("inf"))
    return (1 - 1 / (1.1 + age * .16)) / (1 + max(0., t - cleared) * .08)


def smoky_seconds(history, key, start, end):
    """Split at visibility samples, including time spent waiting for the alarm."""
    if not history or key is None or end <= start:
        return 0.
    field = getattr(history, "fds", None)
    if not field or key not in field.owners:
        return max(0., end-max(start,history.smoke.get(key,float("inf"))))
    seconds = 0.
    while start < end:
        i = field.index(start)
        stop = min(end,field.times[i+1]) if i+1<len(field.times) else end
        if obscurity(history,key,(start+stop)*.5)>0:
            seconds += stop-start
        start = stop
    return seconds


def heat(history, key, t):
    # A relative colour scale for visualization. No temperatures inferred.
    begin = history.smoke.get(key, float("inf"))
    end = history.cleared.get(key, float("inf"))
    if history.burning(key, t):
        return 1.0
    if key in getattr(history,"outside",()):
        return obscurity(history,key,t)
    return min(0.75, max(0.0, (t - begin) / 45)) * (1 if t < end else max(0, 1 - (t - end) / 15))


def assist(states, search, base):
    free = [s for s in states if s.role == "LIMITED" and s.node is not None]
    for s in states:
        if s.role != "HELPER" or s.node is None or not free:
            continue
        path = search(s.node, {v.node for v in free}, base + s.delay, s.speed, True)
        if not path or len(path) > 18:
            continue
        partner = next(p for p in free if p.node == path[-1])
        free.remove(partner)
        s.meet = partner
        partner.helper = s
        s.route = path[1:]
        s.partner = partner.actor
        partner.partner = s.actor


class Traffic:
    """Reserve time on a graph link and its arrival cell, including reverse traversal."""

    def __init__(self, points, unit):
        self.positions = {k: p * unit for k, p in points.items()}
        self.active = {}
        self.buckets = {k: tuple(round(v * unit / 0.18) for v in p) for k, p in points.items()}
        self.until = {}
        self.links = {}
        self.previous = {}
        self.theta = False

    def hold(self, node, now, until, index):
        if self.theta and until > now:
            p = self.positions[node]
            self.active[index] = (p, p * 0, now, until)

    def pace_time(self, a, b, now, dt, index):
        """Bound speed by acceleration, turn angle, space and the moving leader."""
        origin = self.positions[a]
        delta = self.positions[b] - origin
        length = delta.length
        if length < 0.01:
            return dt
        direction = delta / length
        previous = self.previous.get(index)
        speed = 0.0
        if previous and now - previous[3] < 0.25:
            speed = max(0.0, previous[1].dot(direction))
        target = length / dt
        load = 0.0
        for other, (start, v, t0, t1) in self.active.items():
            if other == index or t1 <= now:
                continue
            offset = start + v * (now - t0) - origin
            forward = direction.dot(offset)
            if forward <= 0.02 or forward > 1.8 or abs(offset.z) > 0.65:
                continue
            lateral = (offset - forward * direction).length
            if lateral >= 0.85:
                continue
            load += (1 - forward / 1.8) * (1 - lateral / 0.85)
            if lateral < 0.42 and v.dot(direction) > 0:
                target = min(target, max(0.18, v.dot(direction) + (forward - 0.55) / 0.85))
        target = max(0.12, target / (1 + 0.38 * load))
        # Piecewise constant acceleration followed by cruising.
        if speed >= target:
            return max(dt, length / target)
        accel = 1.3
        ramp = (target**2 - speed**2) / (2 * accel)
        if ramp >= length:
            return max(dt, ((speed**2 + 2 * accel * length) ** 0.5 - speed) / accel)
        return max(dt, (target - speed) / accel + (length - ramp) / target)

    def wait(self, a, b, now, dt, index):
        x, y = self.buckets[a], self.buckets[b]
        until, owner = self.until.get(y, (now, -1))
        clear = until - dt if owner != index else now
        clear = max(clear, self.links.get((y, x), now) if x != y else now)
        # Compare actual motion on adjacent edges too. Stair landings can
        # contain several graph nodes only centimetres apart.
        start = self.positions[a]
        velocity = (self.positions[b] - start) / dt
        for other, (origin, v, t0, t1) in tuple(self.active.items()):
            if t1 <= now:
                del self.active[other]
                continue
            if other == index:
                continue
            offset = start - origin - v * (now - t0)
            if self.theta:
                # The other pedestrian can reach a landing and stop there before
                # our own step ends. Check both intervals of relative motion.
                span = min(dt,t1-now)
                rel = velocity-v
                if offset.dot(rel)<0:
                    u = min(span, -offset.dot(rel)/max(1e-8,rel.length_squared))
                    if (offset+rel*u).length_squared < .34**2:
                        clear = max(clear,t1+.04)
                if span < dt:
                    gap = offset + rel*span
                    if gap.dot(velocity)<0:
                        u = min(dt-span,-gap.dot(velocity)/max(1e-8,velocity.length_squared))
                        if (gap+velocity*u).length_squared < .34**2:
                            clear = max(clear,t1+.04)
                continue
            if (start - origin - v * (t1 - t0)).length < 0.15:
                # Clear the landing before the next pedestrian arrives.
                continue
            if offset.dot(velocity) > 0 and v.dot(velocity) > 0:
                # The leader must keep moving when a faster follower catches up.
                continue
            rel = velocity - v
            if offset.dot(rel) >= 0:
                continue
            closest = min(t1 - now, dt, -offset.dot(rel) / max(1e-8, rel.length_squared))
            if (offset + rel * closest).length_squared < 0.34**2:
                clear = max(clear, t1 + 0.04)
        return max(0.0, clear - now)

    def occupy(self, a, b, now, dt, index, stairs):
        start = self.positions[a]
        self.active[index] = (start, (self.positions[b] - start) / dt, now, now + dt)
        self.previous[index] = self.active[index]
        x, y = self.buckets[a], self.buckets[b]
        self.links[x, y] = now + dt
        self.until[y] = (now + dt + (1.3 if stairs else 0.53), index)


def profile(scene, route, elapsed, history, base, points, unit):
    path, costs, v, delay, _, name, dest, _ = route
    lookup = getattr(history, "lookup", {}) if history else {}
    distance, smoked, waiting, speed = 0.0, 0.0, 0.0, 0.0
    key = lookup.get(tuple(path[0]))
    smoked = smoky_seconds(history,key,base,base+min(delay,elapsed))
    for i, (a, b) in enumerate(zip(path, path[1:])):
        start = delay + costs[i] / v
        end = delay + costs[i + 1] / v
        if start > elapsed:
            break
        dt = min(end, elapsed) - start
        length = (a - b).length * unit
        speed = length / max(0.00001, end - start)
        distance += speed * dt
        if length < 1e-6:
            waiting += dt
        key = lookup.get(tuple(a), lookup.get(tuple(b)))
        smoked += smoky_seconds(history,key,base+start,base+min(end,elapsed))
    finish = delay + costs[-1] / v
    if elapsed >= finish:
        speed = 0
        key = lookup.get(tuple(path[-1]))
        if not dest:
            smoked += smoky_seconds(history,key,base+finish,base+elapsed)
    visibility = 20*(1-obscurity(history,key,base+elapsed)) if history else 20
    if history and getattr(history,"fds",None):
        measured = history.fds.readings(key,base+elapsed)[1]
        if measured is not None:
            visibility = measured
    return distance, speed, smoked, min(100, distance * 0.75), visibility, waiting
