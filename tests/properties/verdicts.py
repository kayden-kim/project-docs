"""Generate ordered result sets, including absent evidence, for both coverage axes."""

from itertools import product
import json
import os
from pathlib import Path
import sys
import unittest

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
        limit = int(sys.argv[1])
        self.assertGreater(limit, 0)
        outcomes = {status: outcome(status, 'formal') for status in severity}
        native = {status: outcome(status, 'properties') for status in severity}
        cases = 0
        for length in range(1, limit + 1):
            ids = [str(i) for i in range(length)]
            rule = {'id': 'r', 'scenarios': [], 'basis': 'contract', 'source': 'implementation', 'description': 'one rule',
                    'coverage': 'direct', 'checks': ids,
                    'properties': {'coverage': 'direct', 'checks': ['p']}}
            policy = {key: {'kind': 'model'} for key in ids}
            policy['p'] = {'kind': 'test'}
            inventory = {'revision': 'v1', 'rules': [rule], 'check_policy': policy}
            for values in product([*severity, None], repeat=length):
                design = {key: outcomes[value] for key, value in zip(ids, values) if value}
                worst = max((v or 'not_run' for v in values), key=severity.index)
                for status in severity:
                    evidence = {'revision': 'v1', 'results': design,
                                'properties': {'p': native[status]}}
                    result = report(inventory, evidence, adopted={})
                    actual = result['rules']['r']['status'], result['properties']['rules']['r']['status']
                    self.assertEqual(actual, (worst, status), (values, status))
                    cases += 1
        if path := os.environ.get('FORMAL_WORKLOAD'):
            Path(path).write_text(json.dumps({'cases': cases}), encoding='utf-8')


if __name__ == '__main__':
    unittest.main(argv=sys.argv[:1])
