"""No combination of partial implementation runs counts as a complete run."""

from itertools import product
import sys
import unittest

from measure_cases import measure_cases
from scripts.formal_coverage import merge_results


class Selection(unittest.TestCase):
    def test_partial_batches_cannot_complete_each_other(self):
        judgment = measure_cases(self)
        modes = ['all', 'changed', 'subsystem', 'no_changes']
        for selection in product(modes, repeat=3 if '--extended' in sys.argv else 2):
            parts = []
            for index, mode in enumerate(selection):
                groups = [] if mode == 'no_changes' else [f'properties/group{index}']
                parts.append({'revision': 'v1', 'inventory_hash': 'inventory', 'results': {},
                              'selection': {'mode': mode, 'groups': groups},
                              'properties': {name: {'status': 'passed'} for name in groups}})
            # A partial run can be reported, but cannot satisfy the completion gate.
            complete = all(mode == 'all' for mode in selection)
            with judgment:
                combined = merge_results(parts, 'v1', 'inventory', complete=False)
                if complete:
                    self.assertEqual(merge_results(parts, 'v1', 'inventory', complete=True), combined)
                else:
                    with self.assertRaisesRegex(ValueError, '전체 기본 구현'):
                        merge_results(parts, 'v1', 'inventory', complete=True)
