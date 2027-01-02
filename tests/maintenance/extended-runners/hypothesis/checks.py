"""One property in four runs. `checks.py <name>` arguments select one; without any, all are collected."""

from pathlib import Path
import sys
import tempfile
import unittest

from hypothesis import assume, given, reproduce_failure, seed, settings, strategies as st
from hypothesis.configuration import set_hypothesis_home_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'native'))
from metering import Meter


set_hypothesis_home_dir(Path(tempfile.gettempdir()) / 'hypothesis')
OPENING, LIMIT = 10, 5
meter = Meter(sequence_limit=LIMIT)


def withdraw(balance, amount, broken):
    """The defect compares each withdrawal with the opening balance instead of the current one."""
    return balance - amount if amount <= (OPENING if broken else balance) else balance


class WalletTest(unittest.TestCase):
    def wallet(self, *, broken=False, keep=lambda withdrawals: True, replay=lambda check: check):
        record = meter.record(self)

        @replay
        @seed(41)
        @settings(max_examples=50, database=None, deadline=None, print_blob=True)
        @given(st.lists(st.integers(1, 10), min_size=1, max_size=LIMIT))
        def check(withdrawals):
            record.start()
            if not keep(withdrawals):
                record.reject()
                assume(False)
            balance = OPENING
            record.prepared()
            for amount in withdrawals:
                balance = withdraw(balance, amount, broken)
            record.judged(balance >= 0, len(withdrawals), {'several': len(withdrawals) > 1})
            self.assertGreaterEqual(balance, 0, 'balance is negative')

        check()

    def test_shrinks(self):
        self.wallet(broken=True)

    def test_replays(self):
        # The line that the run of test_shrinks reported.
        self.wallet(broken=True, replay=reproduce_failure('6.179.0', b'AAFBAQFBCgA='))

    def test_discards(self):
        self.wallet(keep=lambda withdrawals: len(withdrawals) > 1)

    def test_exhausts(self):
        self.wallet(keep=lambda withdrawals: False)


def load_tests(loader, tests, pattern):
    """formal_python.py runs a whole module as one check, so its argument names the test of this check."""
    return unittest.TestSuite([WalletTest(sys.argv[1])]) if len(sys.argv) == 2 else tests
