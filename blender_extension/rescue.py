"""Automatic assistance during a building walkthrough. Times are relative to playback."""

from dataclasses import dataclass
from math import inf


@dataclass
class Carry:
    helper: str
    person: str
    start: float
    lift: float = inf
    pickup: float = inf
    end: float = inf
    delivered: bool = False
    rest: object = None
    scale: float = 1.0
    width: float = 0.0


class Rescue:
    def __init__(
        self, history, cfg, points, walk, assembly, closed, nav, base, unit, search, clear
    ):
        self.history = history
        self.enabled = bool(assembly and cfg.smoke_response and cfg.rescue_people)
        self.points, self.walk, self.assembly = points, walk, assembly
        self.closed, self.original, self.nav = closed, set(closed), nav
        self.base, self.unit, self.search, self.clear = base, unit, search, clear
        self.radius = cfg.rescue_radius
        self.scene = cfg.id_data
        self.spots = set()
        self.pending = {}
        self.assigned = set()
        history.carries = []

    def fallen(self, person, node):
        person.node = node
        self.pending[person.actor] = person
        self.closed.add(node)

    def follow(self, helper, t):
        """One moving body reserves the corridor, two individual trajectories are recorded."""
        patient = helper.patient
        cost = (t - patient.delay) * patient.speed / self.unit
        if cost > patient.costs[-1] + 1e-7:
            patient.path.append(helper.path[-1].copy())
            patient.costs.append(cost)
        patient.node = helper.node

    def rest_offset(self, node):
        # Set the passenger down inside the marked zone, beside the arrival point.
        center = self.points[node]
        zone = self.scene.objects[self.assembly[node]]
        inverse = zone.matrix_world.inverted_safe()
        limit = zone.empty_display_size if zone.type == "EMPTY" else 0.5
        options = [k for k in self.walk[node] if k[0] == node[0]]
        options += [n for k in options for n in self.walk[k] if n[0] == node[0]]
        for n in sorted(set(options), key=lambda k: (-abs(self.points[k].x - center.x), k)):
            p = self.points[n]
            if (
                n in self.spots
                or n in self.closed
                or n == node
                or max(abs(c) for c in (inverse @ p).xy) > limit
                or not self.clear(center, p)
            ):
                continue
            self.spots.add(n)
            return p - center
        return center * 0.0

    def release(self, helper, now, delivered=False):
        job = helper.job
        if job is None:
            return
        patient = helper.patient
        job.end = now - self.base
        job.delivered = delivered
        self.assigned.discard(patient.actor)
        if helper.carrying:
            self.follow(helper, job.end)
            if delivered:
                patient.destination = helper.destination
                job.rest = self.rest_offset(helper.node)
            else:
                node = self.history.lookup.get(tuple(helper.path[-1]), helper.node)
                self.fallen(patient, node)
        else:
            helper.retry = now + 3.0
        helper.patient = helper.job = None
        helper.carrying = False
        helper.route = []

    def eligible(self, s):
        return (
            self.enabled
            and not s.job
            and not s.held
            and not s.tool
            and not s.meet
            and not s.helper
            and not getattr(s, "supported", False)
            and s.role != "LIMITED"
            and s.breath
            and s.breath.down is None
            and s.breath.values[-1] < 0.7 * s.breath.limit
        )

    def reachable(self, patient, node, now):
        p, q = self.points[node], patient.path[-1]
        delta = (p - q) * self.unit
        if delta.length > 0.85 or abs(delta.z) > 0.4:
            return False
        if self.history.burning(patient.node, now) or self.history.burning(node, now):
            return False
        f = self.history.fds
        if f and (not f.pace(patient.node, f.index(now)) or not f.pace(node, f.index(now))):
            return False
        return self.clear(p, q)

    def can_leave(self, patient, node, now, speed, width):
        # A casualty in a doorway only blocks that doorway until lifted.
        old = patient.node
        reopen = old not in self.original and all(
            p is patient or p.node != old for p in self.pending.values()
        )
        if reopen:
            self.closed.discard(old)
            if self.nav:
                self.nav.lines.clear()
        try:
            return bool(self.search(node, self.assembly, now, speed * 0.62, True, width=width))
        finally:
            if reopen:
                self.closed.add(old)

    def offer(self, s, now):
        if not self.pending or s.retry > now or not self.eligible(s):
            return
        candidates = []
        for name, patient in self.pending.items():
            if name in self.assigned:
                continue
            distance = (self.points[s.node] - patient.path[-1]).length * self.unit
            if distance <= self.radius:
                candidates.append((distance, patient.breath.down, name))
        if not candidates:
            return
        s.retry = now + 2.0
        for _, _, name in sorted(candidates):
            patient = self.pending[name]
            # Approach from a connected neighbour, never through the fallen body.
            adjacent = self.walk[patient.node]
            nearby = set(adjacent)
            for n in adjacent:
                nearby.update(self.walk[n])
            nodes = {
                k
                for k in sorted(nearby)
                if k not in self.closed and self.reachable(patient, k, now)
            }
            if self.reachable(patient, s.node, now):
                nodes.add(s.node)
            # The reclined mesh is rotated by 90 degrees in playback.
            from .playback import passenger_span

            width = max(s.width + patient.width, passenger_span()[1] * patient.span)
            # The closest pickup point may be too tight to turn with a passenger.
            while nodes:
                approach = self.search(s.node, nodes, now, s.speed, True)
                if not approach:
                    nodes.clear()
                    break
                length = sum(
                    (self.points[a] - self.points[b]).length * self.unit
                    for a, b in zip(approach, approach[1:])
                )
                at = now + length / s.speed + 2
                if (
                    length <= self.radius
                    and self.reachable(patient, approach[-1], at)
                    and self.can_leave(patient, approach[-1], at, s.speed, width)
                ):
                    break
                nodes.remove(approach[-1])
            if not nodes:
                continue
            s.job = Carry(s.actor, name, now - self.base)
            s.job.width = width
            s.job.scale = s.height / max(0.001, patient.height)
            s.patient = patient
            self.history.carries.append(s.job)
            self.assigned.add(name)
            s.route = approach[1:]
            return

    def update(self, s, now, blocked):
        """Return the duration of a stationary lift or zero for an ordinary step."""
        if not self.enabled or s.carrying:
            return 0.0
        if s.job and (
            blocked
            or any(self.history.burning(self.nav.cell(k) if self.nav else k, now) for k in s.route)
        ):
            self.release(s, now)
        self.offer(s, now)
        if not s.job or s.route:
            return 0.0
        patient = s.patient
        if not self.reachable(patient, s.node, now):
            self.release(s, now)
            return 0.0
        if s.job.lift == inf:
            s.job.lift = now - self.base
            return 2.0
        if not self.can_leave(patient, s.node, now, s.speed, s.job.width):
            self.release(s, now)
            return 0.0
        s.job.pickup = now - self.base
        s.carrying = True
        cost = (s.job.lift - patient.delay) * patient.speed / self.unit
        if cost > patient.costs[-1] + 1e-7:
            patient.path.append(patient.path[-1])
            patient.costs.append(cost)
        old = patient.node
        self.pending.pop(patient.actor)
        if old not in self.original and all(p.node != old for p in self.pending.values()):
            self.closed.discard(old)
            if self.nav:
                # A formerly blocked cell may have invalidated cached sight lines.
                self.nav.lines.clear()
        self.follow(s, s.job.pickup)
        return 0.0
