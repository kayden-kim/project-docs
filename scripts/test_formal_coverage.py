# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Check rule accounting and the reporting/CI distinction."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if __name__ == '__main__':
    sys.dont_write_bytecode = True

from formal_coverage import report


SCRIPT = Path(__file__).with_name('formal_coverage.py').resolve()
RULE = {'id': 'refund', 'description': '중복 환불 금지', 'source': 'orders:cancel',
        'basis': 'orders.md:SCN-1', 'coverage': 'direct', 'checks': ['retry', 'race']}
EDGE = {'id': 'timeout', 'description': '응답 유실', 'coverage': 'partial',
        'checks': ['retry'], 'note': '재시도 한 번만 검사'}
PASSED = {'status': 'passed', 'evidence': 'ci/1'}
FAILED = {'status': 'failed', 'evidence': 'ci/2'}


def inventory(*rules):
    return {'revision': 'v2', 'rules': list(rules)}


def results(**checks):
    return {'revision': 'v2', 'results': checks}


class CoverageTest(unittest.TestCase):
    def test_counterexample_counts_as_covered_even_with_a_missing_check(self):
        data = inventory(dict(RULE, boundaries=[EDGE]),
                         dict(RULE, id='other', checks=['race']),
                         dict(RULE, id='unknown', coverage='unclassified', checks=[], note='확인 중'),
                         dict(RULE, id='gap', coverage='none', checks=[], note='시간을 모델링하지 않음'))
        output = report(data, results(retry=FAILED))
        rules = output['summary']['rules']
        self.assertEqual(rules['direct_percent'], 50)
        self.assertEqual(rules['status'], {'passed': 0, 'failed': 1, 'not_run': 1, 'unmapped': 2})
        self.assertEqual(output['missing_results'], ['race'])
        self.assertEqual(output['summary']['boundaries']['direct_percent'], 0)
        self.assertEqual(output['boundaries']['refund/timeout']['status'], 'failed')

    def test_all_linked_checks_are_required(self):
        data = inventory(RULE)
        self.assertEqual(report(data, results(retry=PASSED))['rules']['refund']['status'], 'not_run')
        self.assertEqual(report(data, results(retry=PASSED, race=PASSED))['rules']['refund']['status'], 'passed')
        self.assertIsNone(report(data)['summary']['boundaries']['direct_percent'])

    def test_delta_keeps_boundary_identity_and_scope_changes(self):
        old = inventory(dict(RULE, boundaries=[EDGE]), dict(RULE, id='gone'))
        new = inventory(dict(RULE, checks=['retry']), dict(RULE, id='new', boundaries=[EDGE]))
        diff = report(new, baseline=old)['comparison']
        self.assertEqual(diff['rules']['removed'], ['gone'])
        before, after = diff['rules']['changed']['refund']['checks']
        self.assertCountEqual(before, ['retry', 'race'])
        self.assertEqual(after, ['retry'])
        self.assertEqual(diff['boundaries']['removed'], ['refund/timeout'])
        self.assertEqual(diff['boundaries']['added'], ['new/timeout'])

    def test_reordering_checks_does_not_change_coverage(self):
        new = inventory(dict(RULE, checks=['race', 'retry']))
        diff = report(new, baseline=inventory(RULE))['comparison']
        self.assertEqual(diff['rules']['changed'], {})

    def test_bad_links_and_ambiguous_inputs_fail(self):
        for invalid in [inventory(RULE, RULE), inventory(dict(RULE, boundaries=[EDGE, EDGE])),
                        inventory(dict(RULE, coverage='none', note='없음')), inventory(dict(RULE, checks=[])),
                        inventory(dict(RULE, coverage='partial')), inventory(dict(RULE, checks=['x', 'x'])),
                        inventory(dict(RULE, coverage='typo')), inventory(dict(RULE, id='a/b'))]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                report(invalid)
        for invalid in [dict(results(), revision='v1'), results(unknown=PASSED),
                        results(retry={'status': 'passed'}), results(race=dict(PASSED, status='skip'))]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                report(inventory(RULE), invalid)

    def test_cli_distinguishes_missing_empty_failed_and_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'formal-coverage.json'
            output = root / '.work/reports/formal-coverage/summary.json'
            run = output.with_name('results.json')

            def cli(expected, *args):
                proc = subprocess.run([sys.executable, SCRIPT, *args], cwd=root, capture_output=True)
                self.assertEqual(proc.returncode, expected, proc.stderr)

            cli(2)
            source.write_text(json.dumps(inventory()), encoding='utf-8')
            run.parent.mkdir(parents=True)
            run.write_text(json.dumps(results()), encoding='utf-8')
            cli(1, '--strict', '--results', run)
            self.assertIsNone(json.loads(output.read_text(encoding='utf-8'))['summary']['rules']['direct_percent'])
            source.write_text(json.dumps(inventory(RULE)), encoding='utf-8-sig')
            cli(0)
            cli(2, '--strict')
            cli(1, '--strict', '--results', run)
            cli(2, '--results', 'missing.json')
            cli(2, '--output', source)
            run.write_text(json.dumps(results(retry=PASSED, race=FAILED)), encoding='utf-8')
            cli(0, '--results', run)
            cli(1, '--strict', '--results', run)
            run.write_text(json.dumps(results(retry=PASSED, race=PASSED)), encoding='utf-8')
            cli(0, '--strict', '--results', run)
            cli(0)
            self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['rules']['refund']['status'], 'not_run')
            run.write_text('{"revision":"v2","results":{},"results":{}}', encoding='utf-8')
            cli(2, '--results', run)


if __name__ == '__main__':
    unittest.main()
