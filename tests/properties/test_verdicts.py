"""Generate ordered result sets, including absent evidence, for both coverage axes."""

from itertools import product
import sys
import unittest

from measure_cases import measure_cases
from scripts.formal_coverage import report


def outcome(status, scope):
    item = dict(status=status, evidence='ci/test.log', collected=1, executed=int(status != 'not_run'), skipped=0,
                run=dict(id='42', at='2026-01-01T00:00:00Z', revision='v1', scope=scope, origin='executed',
                         input_hash='inputs', log_hash='log', observed=True))
    if scope == 'formal':
        item['run']['workload'] = {'states': 1}
    if status == 'not_run':
        item['reason'] = 'filtered'
    return item


class Verdicts(unittest.TestCase):
    def test_each_axis_depends_only_on_its_own_worst_result(self):
        # A missing result must be as restrictive as an explicit non-run.
        severity = ['passed', 'not_run', 'failed']
        limit = 5 if '--extended' in sys.argv else 2
        outcomes = {status: outcome(status, 'formal') for status in severity}
        native = {status: outcome(status, 'properties') for status in severity}
        adopted = {'limits.md:SCN-1': {}}
        judgment = measure_cases(self)
        for length in range(1, limit + 1):
            ids = [str(i) for i in range(length)]
            rule = {'id': 'r', 'scenarios': list(adopted), 'source': 'implementation', 'description': 'one rule',
                    'coverage': 'direct', 'checks': ids,
                    'properties': {'coverage': 'direct', 'checks': ['p']},
                    'boundaries': [{'id': 'edge', 'description': 'limit reached',
                                    'coverage': 'direct', 'checks': [ids[0]],
                                    'properties': {'coverage': 'none', 'note': 'no edge input yet'}}]}
            policy = {key: {'kind': 'model'} for key in ids}
            policy['p'] = {'kind': 'test'}
            inventory = {'revision': 'v1', 'rules': [rule], 'check_policy': policy}
            for values in product([*severity, None], repeat=length):
                design = {key: outcomes[value] for key, value in zip(ids, values) if value}
                worst = max((v or 'not_run' for v in values), key=severity.index)
                for status in severity:
                    evidence = {'revision': 'v1', 'results': design,
                                'properties': {'p': native[status]}}
                    with judgment:
                        result = report(inventory, evidence, adopted=adopted)
                        actual = result['rules']['r']['status'], result['properties']['rules']['r']['status']
                        self.assertEqual(actual, (worst, status), (values, status))
                        self.assertEqual(result['scenario_completeness'],
                                         {'design': {'all_direct': 1}, 'properties': {'has_unmapped': 1}})
