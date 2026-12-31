"""Hypothesis example: a repeated request key is accepted only the first time.

Dependency: hypothesis==6.179.0. Run with `python scripts/formal_python.py <this file>`.
"""

import json
import os
from pathlib import Path
import tempfile
import unittest

from hypothesis import given, seed, settings, strategies as st
from hypothesis.configuration import set_hypothesis_home_dir

from ledger import Ledger


# Keep Hypothesis caches out of the work tree; the runner gives each check its own temp directory.
set_hypothesis_home_dir(Path(tempfile.gettempdir()) / 'hypothesis')
LIMIT = 8


class SequenceTest(unittest.TestCase):
    def test_accepts_each_key_once(self):
        cases = duplicates = longest = 0
        shrinking = False

        @seed(41)
        @settings(max_examples=100, database=None, deadline=None)
        @given(st.lists(st.integers(0, 3), min_size=1, max_size=LIMIT))
        def check(keys):
            nonlocal cases, duplicates, longest, shrinking
            ledger = Ledger()
            duplicate, valid = False, True
            for index, key in enumerate(keys):
                first = key not in keys[:index]
                duplicate |= not first
                if ledger.accept(key) != first:
                    valid = False
                    break
            # Include the first counterexample and only the prefix actually executed, not shrinking.
            if not shrinking:
                cases += 1
                duplicates += duplicate
                longest = max(longest, index + 1)
            shrinking |= not valid
            self.assertTrue(valid, f'acceptance disagrees with the prefix at step {index}')

        try:
            check()
        finally:
            if target := os.environ.get('FORMAL_WORKLOAD'):
                Path(target).write_text(json.dumps({
                    'cases': cases, 'class_hits': {'duplicate': duplicates},
                    'sequence_limit': LIMIT, 'max_sequence': longest}), encoding='utf-8')
