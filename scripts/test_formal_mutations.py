# /// script
# requires-python = ">=3.11"
# ///
"""Check that only a specific failure on top of a passing normal check counts as detection."""

import copy
from pathlib import Path
import sys
import unittest

if __name__ == '__main__':
    sys.dont_write_bytecode = True

from formal_coverage import read, report
from formal_mutations import summarize


SCENARIO = 'orders.md:SCN-1'
DATA = {'revision': 'v2', 'rules': [{
    'id': 'refund', 'description': '중복 환불 금지', 'source': 'orders:cancel', 'scenarios': [SCENARIO],
    'coverage': 'direct', 'checks': ['model', 'race'],
    'properties': {'coverage': 'direct', 'checks': ['prop']},
    'boundaries': [{'id': 'timeout', 'description': '응답 유실', 'coverage': 'direct', 'checks': ['model'],
                    'properties': {'coverage': 'direct', 'checks': ['prop']}}],
}]}


def normal(check, status='passed', scope='formal', origin='executed'):
    result = dict(status=status, evidence=f'ci/{check}.log', collected=1, executed=int(status != 'not_run'),
                  skipped=0, run=dict(id=f'run-{check}', at='2026-01-01T00:00:00Z', revision='v2', scope=scope,
                                      origin=origin, observed=True, input_hash='inputs', log_hash='log'))
    if status == 'not_run':
        result['reason'] = 'filtered'
    return result


def make_report(design=None, properties=None):
    results = {'revision': 'v2',
               'results': {'model': normal('model')} if design is None else design,
               'properties': {'prop': normal('prop', scope='properties')} if properties is None else properties}
    return report(DATA, results, adopted={SCENARIO: {}})


def mutant(axis='design', target='refund', check='model'):
    return {'axis': axis, 'target': target, 'check': check,
            'description': '멱등 키 검사 제거', 'expected': 'Invariant NoDoubleRefund'}


def record(status='failed', check='model', name='m', failure='Invariant NoDoubleRefund'):
    row = {'status': status, 'evidence': f'ci/mutants/{name}.log', 'baseline_run': f'run-{check}'}
    if status == 'failed':
        row['failure'] = failure
    return row


def runs(**records):
    return {'revision': 'v2', 'mutations': records}


class MutationTest(unittest.TestCase):
    def judge(self, row, base=None):
        output = summarize({'m': mutant()}, None if row is None else runs(m=row), base or make_report())
        return output['items']['m']

    def test_copied_mutation_results_never_change_the_normal_verdict(self):
        templates = Path(__file__).resolve().parents[1] / 'docs/templates'
        catalog = read(templates / 'formal-coverage.template.json')
        runs = read(templates / 'formal-mutations.template.json')
        rule = catalog['rules'][0]
        tags = dict.fromkeys([*rule['scenarios'], *catalog['scenario_exclusions']], {})
        results = {'revision': catalog['revision'], 'results': {}, 'properties': {}}
        for axis, scope, row, run_id in [('results', 'formal', rule, 'orders-model-42'),
                                         ('properties', 'properties', rule['properties'], 'orders-tests-42')]:
            for check in row['checks']:
                item = normal(check, scope=scope)
                item['run'].update(id=run_id, revision=catalog['revision'])
                if scope == 'properties':
                    item['run']['workload'] = {'cases': 120}
                results[axis][check] = item
        output = report(catalog, results, adopted=tags, mutations=runs)
        self.assertEqual(output['mutations']['summary']['design']['detected'], 1)
        self.assertEqual(output['mutations']['summary']['properties']['survived'], 1)
        for axis in (output, output['properties']):
            self.assertEqual(axis['rules'][rule['id']]['status'], 'passed')

    def test_same_rule_is_judged_separately_per_axis(self):
        catalog = {'design-key': mutant(), 'code-key': mutant('properties', 'refund/timeout', 'prop')}
        current = make_report()
        before = copy.deepcopy(current)
        output = summarize(catalog, runs(**{'design-key': record(name='design'),
                                            'code-key': record('passed', 'prop', 'code')}), current)
        self.assertEqual(current, before)
        self.assertEqual(output['summary']['design'], {
            'total': 1, 'detected': 1, 'survived': 0, 'inconclusive': 0, 'not_run': 0,
            'detected_percent': 100.0})
        self.assertEqual(output['summary']['properties'], {
            'total': 1, 'detected': 0, 'survived': 1, 'inconclusive': 0, 'not_run': 0,
            'detected_percent': 0.0})
        item = output['items']['code-key']
        self.assertEqual((item['target'], item['check'], item['normal_status'], item['mutant_status']),
                         ('refund/timeout', 'prop', 'passed', 'passed'))

    def test_absent_and_skipped_runs_stay_in_the_denominator(self):
        catalog = {name: mutant() for name in ('done', 'missing', 'skipped')}
        output = summarize(catalog, runs(done=record(), skipped=record('not_run', name='skip')), make_report())
        counts = output['summary']['design']
        self.assertEqual((counts['total'], counts['detected'], counts['not_run'], counts['detected_percent']),
                         (3, 1, 2, 33.33))
        self.assertEqual(output['items']['skipped']['reason'], 'ci/mutants/skip.log')
        self.assertIsNone(output['summary']['properties']['detected_percent'])
        self.assertEqual(summarize(catalog, None, make_report())['summary']['design']['not_run'], 3)

    def test_no_credit_without_a_current_normal_pass(self):
        for design in ({}, {'model': normal('model', 'failed')}, {'model': normal('model', 'not_run')},
                       {'model': normal('model', origin='previous')}):
            for status in ('failed', 'passed'):
                with self.subTest(design=design, status=status):
                    self.assertEqual(self.judge(record(status), make_report(design))['verdict'], 'inconclusive')

    def test_reused_design_pass_is_a_baseline(self):
        base = make_report({'model': normal('model', origin='reused')})
        self.assertEqual(self.judge(record(), base)['verdict'], 'detected')

    def test_setup_or_unrelated_failure_is_not_detection(self):
        for failure in ('SyntaxError in model', 'Invariant TypeOK'):
            with self.subTest(failure=failure):
                self.assertEqual(self.judge(record(failure=failure))['verdict'], 'inconclusive')

    def test_wrong_links_are_rejected(self):
        for spec in (mutant(target='refund/timeout', check='race'), mutant(target='refund/unknown'),
                     mutant(target='unknown'), mutant(check='prop'), mutant('properties'),
                     mutant(axis='results'), {**mutant(), 'note': 'x'}, {**mutant(), 'expected': ''},
                     {**mutant(), 'target': ['refund']}):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                summarize({'m': spec}, None, make_report())

    def test_invalid_runs_are_rejected(self):
        good = record()
        for value in ([], {'revision': 'v1', 'mutations': {}}, {'revision': 'v2'},
                      {'revision': 'v2', 'mutations': []}, runs(unknown=good), runs(m=None),
                      runs(m={**good, 'status': 'error'}), runs(m={**good, 'extra': 'x'}),
                      runs(m={**good, 'evidence': ' '}), runs(m={**good, 'baseline_run': 'run-old'}),
                      runs(m={key: v for key, v in good.items() if key != 'failure'}),
                      runs(m={**record('passed'), 'failure': 'x'}),
                      runs(m={**good, 'evidence': 'ci/model.log'}),
                      runs(m={**good, 'evidence': 'ci/prop.log'})):
            with self.subTest(runs=value), self.assertRaises(ValueError):
                summarize({'m': mutant()}, value, make_report())

    def test_one_artifact_cannot_prove_two_mutants(self):
        with self.assertRaises(ValueError):
            summarize({'a': mutant(), 'b': mutant()}, runs(a=record(), b=record()), make_report())


if __name__ == '__main__':
    unittest.main()
