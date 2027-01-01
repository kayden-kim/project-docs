"""Measure property cases. The test owns its inputs, expectations and verdicts.

Make one `Meter(sequence_limit)` per test module and one `meter.record(self)` per test. Each case is
`start()`, build the product state, `prepared()`, judge, `judged(...)`; a precondition that discards the
input calls `reject()`. Call `start()` once the input is ready; a test that draws its input inside the case
calls `start()` before it and `generated()` after it. Counting stops at the first case that fails or raises:
what follows is shrinking or replay. A plain unittest run has no FORMAL_WORKLOAD and writes nothing.
"""

from collections import Counter
import json
import os
from pathlib import Path
import time


class Record:
    """The judged cases of one test."""

    def __init__(self):
        self.cases = self.rejected = self.max_sequence = self.setup_ns = self.judge_ns = 0
        self.generation_ns = self.split = 0  # split: judged cases that timed their generation apart.
        self.classes = Counter()
        self._open = self._failed = False

    def start(self):
        self._failed |= self._open  # The previous case raised before its verdict.
        self._open = True
        self._generated = None
        self._started = self._ready = time.perf_counter_ns()

    def generated(self):
        """End the input generation of the current case; setup starts here."""
        self._generated = self._ready = time.perf_counter_ns()

    def prepared(self):
        self._ready = time.perf_counter_ns()

    def reject(self):
        self._open = False
        self.rejected += not self._failed

    def judged(self, valid, steps, classes):
        """`steps` were executed; `classes` maps each label to whether this case belongs to it."""
        judged = time.perf_counter_ns()
        self._open = False
        if not self._failed:
            self.cases += 1
            self.classes.update({name: int(hit) for name, hit in classes.items()})
            self.max_sequence = max(self.max_sequence, steps)
            begin = self._started
            if self._generated is not None:
                self.generation_ns += self._generated - begin
                self.split += 1
                begin = self._generated
            self.setup_ns += self._ready - begin
            self.judge_ns += judged - self._ready
        self._failed |= not valid


class Meter:
    def __init__(self, sequence_limit):
        self.sequence_limit, self.records = sequence_limit, {}

    def record(self, test):
        """A record under the ID that formal_python.py collects for this test method."""
        record = self.records[test.id().removeprefix(f'{type(test).__module__}.')] = Record()
        test.addCleanup(self.write)
        return record

    def write(self):
        if not (target := os.environ.get('FORMAL_WORKLOAD')):
            return
        records, classes = self.records.values(), Counter()
        for record in records:
            classes.update(record.classes)  # Unlike Counter addition, this keeps zero counts.
        workload = {name: sum(getattr(record, name) for record in records)
                    for name in ('cases', 'rejected', 'setup_ns', 'judge_ns')}
        # An incomplete generation total is left out; setup never includes it.
        if workload['cases'] and sum(record.split for record in records) == workload['cases']:
            workload['generation_ns'] = sum(record.generation_ns for record in records)
        workload.update(class_hits=classes, sequence_limit=self.sequence_limit,
                        max_sequence=max(record.max_sequence for record in records))
        if os.environ.get('FORMAL_COLLECT_IDS') == '1':  # Only a check with test_ids counts per test.
            workload['test_cases'] = {name: record.cases for name, record in self.records.items()}
            workload['test_class_hits'] = {name: record.classes for name, record in self.records.items()}
        Path(target).write_text(json.dumps(workload), encoding='utf-8')
