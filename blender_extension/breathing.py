"""Individual smoke histories for the educational preview, independent of playback FPS."""

from bisect import bisect_right
from math import inf
from . import dynamics
from .engineering import cumulative

UP, LOW, CRAWL, DOWN = range(4)
LABELS = ("Стоит", "Пригнулся", "Ползёт", "Без сознания")


class Exposure:
    """Track increments at local probes, or a separate illustrative smoke score."""

    def __init__(self, history, start, base, cfg):
        self.history = history
        self.field = history.fds
        self.measured = bool(self.field and any("FED" in cols for cols in self.field.columns))
        self.base = base
        self.limit = cfg.fed_limit if self.measured else 100.0
        self.rate = cfg.smoke_load
        self.times = [-base]
        self.values = [0.0]
        self.changes = [(-base, UP)]
        self.last = start
        self.down = None
        self.posture(start, 0.0)

    def posture(self, k, now):
        if self.down is not None:
            return DOWN
        level = dynamics.obscurity(self.history, k, now)
        # Hysteresis prevents rapid switching at a smoke boundary.
        old = self.changes[-1][1]
        if level >= (0.68 if old == CRAWL else 0.76):
            mode = CRAWL
        elif level >= (0.30 if old != UP else 0.38):
            mode = LOW
        else:
            mode = UP
        if mode != old:
            self.changes.append((now - self.base, mode))
        return mode

    def advance(self, k, now, departure=None):
        """Hold through reaction time. For a step use half its time at each endpoint."""
        if self.down is not None:
            return
        start = self.base + self.times[-1]
        if departure is not None:
            self.integrate(self.last, start, min(now, departure))
            start = max(start, departure)
        if k != self.last:
            middle = (start + now) * 0.5
            self.integrate(self.last, start, middle)
            start = middle
        self.integrate(k, start, now)
        self.last = k
        self.posture(k, now)

    def integrate(self, k, t, end):
        field = self.field
        sensor = field.owners.get(k) if field else None
        col = field.columns[sensor].get("FED") if sensor is not None else None
        start_smoke = self.history.smoke.get(k, inf)
        while t < end and self.down is None:
            self.posture(k, t)
            # Sample the preview curve during long waits, and always split
            # at measurement instants to preserve short peaks and probe resets.
            right = end
            if t < start_smoke:
                right = min(end, start_smoke)
            elif t < start_smoke + 120:
                right = min(end, t + 0.5)
            if field:
                i = field.index(t) + 1
                if i < len(field.times):
                    right = min(right, field.times[i])
            if self.measured:
                increment = 0.0
                if col is not None and field.times[0] <= t < field.times[-1]:
                    increment = max(0.0, cumulative(field, col, right) - cumulative(field, col, t))
            else:
                height=(1.6,1.05,.48,.18)[self.changes[-1][1]]
                level = dynamics.obscurity(self.history, k, (t + right) * 0.5,height)
                increment = self.rate * level**2 * (right - t)
            value = self.values[-1] + increment
            if value >= self.limit:
                right = t + (right - t) * (self.limit - self.values[-1]) / increment
                self.down = right - self.base
                self.changes.append((self.down, DOWN))
                value = self.limit
            self.times.append(right - self.base)
            self.values.append(value)
            t = right

    def sample(self, t):
        i = max(0, bisect_right(self.times, t) - 1)
        value = self.values[i]
        if i + 1 < len(self.times):
            fraction = (t - self.times[i]) / (self.times[i + 1] - self.times[i])
            value += max(0.0, fraction) * (self.values[i + 1] - value)
        j = max(0, bisect_right(self.changes, t, key=lambda change: change[0]) - 1)
        return self.changes[j][1], value

    def blend(self, t):
        j = max(0, bisect_right(self.changes, t, key=lambda change: change[0]) - 1)
        start, mode = self.changes[j]
        previous = self.changes[max(0, j - 1)][1]
        f = min(1.0, max(0.0, (t - start) / (0.7 if mode == DOWN else 0.45)))
        return previous, mode, f * f * (3 - 2 * f)


def stop(state, events, unit):
    """Truncate the most recent step or wait exactly at the dose crossing."""
    t = state.breath.down
    state.destination = None
    if t <= state.delay:
        state.delay = max(0.0, t)
        state.path = state.path[:1]
        state.costs = [0.0]
    else:
        distance = (t - state.delay) * state.speed / unit
        if len(state.path) > 1 and distance < state.costs[-1]:
            x, y = state.costs[-2:]
            state.path[-1] = state.path[-2].lerp(state.path[-1], max(0.0, (distance - x) / (y - x)))
            state.costs[-1] = distance
        elif distance > state.costs[-1] + 1e-6:
            state.path.append(state.path[-1])
            state.costs.append(distance)
    if state.held:
        event = events[state.actor]
        event["drop"] = event["release"] = t
        event["interrupted"] = t
        if state.pending is not None:
            event["actions"].pop()
            event["targets"].pop()
        state.held = state.pending = None
    state.route = []
    state.meet = None


def finish(history, routes, base, duration):
    """Unreachable occupants continue breathing in place after the queue empties."""
    tracks = getattr(history, "breathing", {})
    for path, costs, v, delay, _, name, dest, _ in routes:
        track = tracks.get(name)
        if track and not dest and track.down is None:
            end = base + duration
            if track.measured:
                end = max(end, track.field.times[-1])
            elif track.last in history.smoke or track.field:
                end = max(end, base + delay + costs[-1] / v + 120)
            track.advance(track.last, end)
    for track in tracks.values():
        if track.down is not None:
            duration = max(duration, track.down + 1.0)
        else:
            duration = max(duration, track.times[-1])
    # A stranded carrier can collapse after the last movement event.
    for job in getattr(history,"carries",()):
        if job.end == inf and tracks[job.helper].down is not None:
            job.end = tracks[job.helper].down
    return duration
