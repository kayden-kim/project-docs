"""Hypothesis example: a repeated request key is accepted only the first time.

Dependency: hypothesis==6.179.0. Run with `python scripts/formal_python.py <this file>`,
or during development with `python -m unittest` from this folder.
"""

from pathlib import Path
import tempfile
import unittest

from hypothesis import given, seed, settings, strategies as st
from hypothesis.configuration import set_hypothesis_home_dir

from ledger import Ledger
from metering import Meter


# Keep Hypothesis caches out of the work tree; the runner gives each check its own temp directory.
set_hypothesis_home_dir(Path(tempfile.gettempdir()) / 'hypothesis')
LIMIT = 8
meter = Meter(sequence_limit=LIMIT)


class SequenceTest(unittest.TestCase):
    def test_accepts_each_key_once(self):
        record = meter.record(self)

        @seed(41)
        @settings(max_examples=100, database=None, deadline=None)
        # The strategy builds only non-empty lists, so no case is discarded before judgement.
        @given(st.lists(st.integers(0, 3), min_size=1, max_size=LIMIT))
        def check(keys):
            record.start()
            ledger = Ledger()
            duplicate, retry, valid = False, False, True
            record.prepared()
            for index, key in enumerate(keys):
                first = key not in keys[:index]
                duplicate |= not first
                retry |= index > 0 and keys[index - 1] == key
                if ledger.accept(key) != first:
                    valid = False
                    break
            record.judged(valid, index + 1, {'duplicate': duplicate, 'retry': retry})
            self.assertTrue(valid, f'acceptance disagrees with the prefix at step {index}')

        check()
