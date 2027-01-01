"""Measure exhaustive, unfiltered enumerations only when the runner requests evidence."""

from contextlib import nullcontext
import json
import os
from pathlib import Path
from time import perf_counter_ns


def measure_cases(test):
    target = os.environ.get('FORMAL_WORKLOAD')
    if not target:
        return nullcontext()
    timer = _Judgments()
    test.addCleanup(timer.write, Path(target))
    return timer


class _Judgments:
    def __init__(self):
        self.cases = self.generation_ns = self.judge_ns = 0
        self.start = perf_counter_ns()

    def __enter__(self):
        # The loop has now built the next input and its expected outcome.
        self.ready = perf_counter_ns()
        self.generation_ns += self.ready - self.start

    def __exit__(self, kind, error, traceback):
        self.start = perf_counter_ns()
        if kind is None or issubclass(kind, AssertionError):
            self.cases += 1
            self.judge_ns += self.start - self.ready

    def write(self, path):
        # Pure report functions: no product state to set up between generating an input and judging it.
        path.write_text(json.dumps({'cases': self.cases, 'rejected': 0, 'generation_ns': self.generation_ns,
                                    'setup_ns': 0, 'judge_ns': self.judge_ns}), encoding='utf-8')
