"""No combination of partial implementation runs counts as a complete run."""

from itertools import product
import sys
import unittest

from measure_cases import measure_cases
from scripts.formal_coverage import merge_results


class Selection(unittest.TestCase):
    def test_partial_batches_cannot_complete_each_other(self):
        modes = ['all', 'changed', 'subsystem', 'no_changes', None]
        size = 3 if '--extended' in sys.argv else 2
        required = {f'check{i}': f'properties/group{i}' for i in range(size)}
        judgment = measure_cases(self)
        for selection in product(modes, repeat=size):
            parts = []
            for (check, group), mode in zip(required.items(), selection):
                part = {'revision': 'v1', 'inventory_hash': 'inventory', 'results': {},
                        'properties': {} if mode == 'no_changes' else {check: {'status': 'passed'}}}
                if mode is not None:
                    part['selection'] = {'mode': mode, 'groups': [] if mode == 'no_changes' else [group]}
                parts.append(part)
            # Even when every producer claims "all", each receipt covers only one group.
            with judgment:
                combined = merge_results(parts, 'v1', 'inventory', required_properties=None)
                self.assertEqual(set(combined['properties']),
                                 {key for key, mode in zip(required, selection) if mode != 'no_changes'})
                with self.assertRaisesRegex(ValueError, '전체 기본 구현'):
                    merge_results(parts, 'v1', 'inventory', required_properties=required)

        for mode in modes:
            part = {'revision': 'v1', 'inventory_hash': 'inventory', 'results': {},
                    'properties': {key: {'status': 'passed'} for key in required}}
            if mode is not None:
                part['selection'] = {'mode': mode, 'groups': list(reversed(required.values()))}
            with judgment:
                if mode == 'all':
                    result = merge_results([part], 'v1', 'inventory', required_properties=required)
                    self.assertEqual(result['properties'], part['properties'])
                else:
                    with self.assertRaisesRegex(ValueError, '전체 기본 구현'):
                        merge_results([part], 'v1', 'inventory', required_properties=required)
