# SPDX-License-Identifier: GPL-3.0-or-later

from collections import deque
from dataclasses import dataclass, field
from heapq import heapify, heappop, heappush
from math import ceil
from random import Random


TRIALS = 30
SMOKE_SPEED_FACTOR = 0.55


@dataclass
class ScenarioResult:
    smoke: dict
    fire: dict
    people: list
    final_second: int
    cleared: dict
    detectors: dict
    wait_for_alarm: bool
    alarm_time: float | None
    sprinkler_times: dict = field(default_factory=dict)
    watered: dict = field(default_factory=dict)

    def burning(self, cell, time):
        return self.fire.get(cell, float("inf")) <= time < self.cleared.get(cell, float("inf"))


def distances(neighbors, sources):
    depth = dict.fromkeys(sources, 0)
    queue = deque(depth)
    while queue:
        cell = queue.popleft()
        for adjacent in neighbors[cell]:
            if adjacent not in depth:
                depth[adjacent] = depth[cell] + 1
                queue.append(adjacent)
    return depth


def smoke_sprinklers(smoke, heads):
    """Illustrative activation two seconds after smoke reaches the head."""
    times, watered, actions = {}, {}, []
    for name, node, cells in heads:
        if node not in smoke or not cells:
            continue
        time = smoke[node] + 2.0
        times[name] = time
        actions.append((time, cells))
        for cell in cells:
            watered[cell] = min(time, watered.get(cell, float("inf")))
    return times, watered, actions


def shortest_route(neighbors, distance_to_exit, start):
    if start not in distance_to_exit:
        return ()
    route = [start]
    while distance_to_exit[route[-1]]:
        cell = route[-1]
        route.append(next(
            candidate for candidate in neighbors[cell]
            if distance_to_exit.get(candidate) == distance_to_exit[cell] - 1
        ))
    return tuple(route)


def fire_history(neighbors, sources, fire_step, manual, sprinklers,gates=None,facade=None):
    parents={}
    if facade:facade.glass.reset()
    pending = [(time, 0, index) for index, (time, _) in enumerate(manual)]
    heapify(pending)
    for cell in sources:
        heappush(pending, (0, 2, (cell, cell)))
    fire = {}
    cleared = {}
    triggers = {}
    armed = dict(enumerate(sprinklers))
    for index, (_, cells) in armed.items():
        for cell in cells:
            triggers.setdefault(cell, []).append(index)
    while pending:
        time, event, target = heappop(pending)
        if event != 2:
            cells = manual[target][1] if event == 0 else sprinklers[target][1]
            for cell in cells:
                cleared.setdefault(cell, time)
            continue
        cell, parent = target
        if parent != cell and cleared.get(parent, float("inf")) <= time:
            continue
        if cell in fire or cell in cleared:
            continue
        fire[cell] = time
        if facade and (parent,cell) in facade.links:
            parents[cell]=parent
            if cell in facade.glass.panes:
                facade.glass.broken[cell]=facade.glass.incoming[parent,cell]
        for index in triggers.get(cell, ()):
            if index in armed:
                delay, _ = armed.pop(index)
                heappush(pending, (time + delay, 1, index))
        for neighbor in neighbors[cell]:
            if neighbor not in fire and neighbor not in cleared:
                step = fire_step[neighbor] if isinstance(fire_step,dict) else fire_step
                if facade:
                    step=facade.travel(cell,neighbor,step)
                depart=max(time,gates.get((cell,neighbor),0)) if gates else time
                arrival=depart+step
                if facade and (cell,neighbor) in facade.links:
                    arrival=facade.glass.transfer(cell,neighbor,depart,step)
                if arrival<float("inf"):
                    heappush(pending, (arrival, 2, (neighbor, cell)))
    if facade:facade.record(parents,fire,cleared)
    return fire, cleared


def exit_time(route, speed, delay, cell_size, smoke, fire, cleared):
    if not route:
        return None
    time = delay
    if fire.get(route[0], float("inf")) <= time < cleared.get(route[0], float("inf")):
        return None
    for previous, cell in zip(route, route[1:]):
        step = cell_size / speed
        if smoke.get(previous, float("inf")) <= time + step or smoke.get(cell, float("inf")) <= time + step:
            step /= SMOKE_SPEED_FACTOR
        time += step
        if any(fire.get(place, float("inf")) <= time < cleared.get(place, float("inf"))
               for place in (previous, cell)):
            return None
    return time


def simulate(neighbors, sources, exits, zones, cell_size, smoke_step, fire_step, manual=(), sprinklers=(),
             detectors=(), wait_for_alarm=False,air=None,spread=None,smoke=None,facade=None):
    if smoke is None:
        from_source = distances(neighbors if air is None else air, sources)
        smoke = {cell: depth * smoke_step for cell, depth in from_source.items()}
    fire, cleared = fire_history(neighbors if spread is None else spread, sources, fire_step, manual, sprinklers,facade=facade)
    readings = {name: (smoke.get(cell), fire.get(cell)) for name, cell in detectors}
    alarm = min((t for t, _ in readings.values() if t is not None), default=None)
    exit_maps = [distances(neighbors, [cell]) for cell in dict.fromkeys(exits)]
    rng = Random(0)
    people = []
    final_time = max(max(fire.values(), default=0), max(cleared.values(), default=0), max(smoke.values(), default=0))
    for name, start, count, speed, delay in zones:
        routes = [shortest_route(neighbors, exit_map, start) for exit_map in exit_maps]
        for number in range(1, count + 1):
            successes = 0
            if wait_for_alarm and alarm is None:
                people.append((name, number, successes))
                continue
            for _ in range(TRIALS):
                trial_speed = speed * rng.uniform(0.8, 1.2)
                trial_delay = max(0, delay + rng.uniform(-3, 3))
                if wait_for_alarm:
                    trial_delay += alarm
                # Try each precomputed shortest route. This gives an optimistic
                # result because availability is evaluated with the full scenario.
                arrival = min(
                    (time for route in routes
                     if (time := exit_time(route, trial_speed, trial_delay, cell_size, smoke, fire, cleared)) is not None),
                    default=None,
                )
                if arrival is not None:
                    successes += 1
                    final_time = max(final_time, arrival)
            people.append((name, number, successes))
    return ScenarioResult(smoke, fire, people, ceil(final_time), cleared, readings, wait_for_alarm, alarm)
