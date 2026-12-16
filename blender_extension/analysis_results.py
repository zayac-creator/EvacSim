# SPDX-License-Identifier: GPL-3.0-or-later

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass


DEPARTURE_INTERVAL = 0.35


@dataclass
class EvacuationSummary:
    total: int
    arrival_times: list
    exit_counts: dict
    arrivals_by_exit: dict

    @property
    def reached(self):
        return len(self.arrival_times)

    @property
    def duration(self):
        return self.arrival_times[-1] if self.arrival_times else 0.0

    def samples(self):
        duration = self.duration
        times = [*(duration * index / 5 for index in range(5)), duration] if duration else [0.0]
        return [(time, bisect_right(self.arrival_times, time)) for time in times]

    def arrived_at(self, second):
        return bisect_right(self.arrival_times, second)

    def exits_at(self, second):
        return {name: bisect_right(times, second) for name, times in self.arrivals_by_exit.items()}


def summarize(routes, exits, total):
    arrival_times = []
    exit_counts = Counter(dict.fromkeys(exits, 0))
    arrivals_by_exit = {name: [] for name in exit_counts}
    for _, lengths, speed, delay, _, _, name, count in routes:
        arrivals = [
            delay + lengths[-1] / speed + index * DEPARTURE_INTERVAL for index in range(count)
        ]
        arrival_times.extend(arrivals)
        if name in exit_counts:
            exit_counts[name] += count
            arrivals_by_exit[name].extend(arrivals)
    for times in arrivals_by_exit.values():
        times.sort()
    return EvacuationSummary(total, sorted(arrival_times), dict(exit_counts), arrivals_by_exit)
