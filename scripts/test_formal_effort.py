# /// script
# requires-python = ">=3.11"
# ///
"""Regression cases for parallel work and unobserved time."""

import sys
import unittest

sys.dont_write_bytecode = True
from formal_effort import measure


WORK = dict(rule='credit', change='retry', actor='A', kind='human', activity='review',
            start='2026-01-01T09:00:00+09:00', end='2026-01-01T09:01:00+09:00')


class EffortTest(unittest.TestCase):
    def test_one_clock_per_worker_and_an_independent_elapsed_time(self):
        rows = [dict(WORK, actor='B'), dict(WORK, start='2026-01-01T00:00:30Z', end='2026-01-01T00:01:30Z'),
                WORK, dict(WORK, kind='automation', actor='ci'),
                dict(WORK, start='2026-01-01T00:01:30Z', end='2026-01-01T00:02:00Z', kind='wait')]
        result = measure(rows, 'credit')['changes']['retry']
        self.assertEqual(result['human'], dict(actor_seconds=150, elapsed_seconds=90, actors={'A': 90, 'B': 60}))
        self.assertEqual(result['wait']['actor_seconds'], 30)
        self.assertEqual(result['automation']['elapsed_seconds'], 60)
        self.assertIsNone(result['agent'])

    def test_other_rule_and_unobserved_work_do_not_fill_human_time(self):
        rows = [dict(WORK, kind='agent'), dict(WORK, actor='B', rule='refund'),
                dict(WORK, actor='C', change='restart')]
        result = measure(rows, 'credit')['changes']
        self.assertIsNone(result['retry']['human'])
        self.assertEqual(result['restart']['human']['actors'], {'C': 60})
        with self.assertRaises(ValueError):
            measure(rows, 'other')

    def test_contradictory_attribution_and_incomplete_intervals_are_rejected(self):
        for update in [dict(change='restart'), dict(rule='refund'), dict(kind='wait'),
                       dict(start=WORK['end']), dict(end='2026-01-01T09:01:00'), dict(end=None)]:
            with self.subTest(update), self.assertRaises(ValueError):
                measure([WORK, dict(WORK, **update)], 'credit')


if __name__ == '__main__':
    unittest.main()
