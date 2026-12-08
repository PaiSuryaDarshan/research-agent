"""Measure elapsed model initialisation without double-counting nested loads."""

import functools
import time
from contextlib import contextmanager


class LoadTimer:
    def __init__(self):
        self.started = time.perf_counter()
        self.intervals = []

    @contextmanager
    def load(self):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.intervals.append((start, time.perf_counter()))

    def wrap(self, function):
        @functools.wraps(function)
        def measured(*args, **kwargs):
            with self.load():
                return function(*args, **kwargs)
        return measured

    def ready(self):
        self.intervals.append((self.started, time.perf_counter()))

    def result(self):
        merged = []
        for start, end in sorted(self.intervals):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        load = sum(end - start for start, end in merged)
        return {"load_seconds": load,
                "convert_seconds": max(0, time.perf_counter() - self.started - load)}
