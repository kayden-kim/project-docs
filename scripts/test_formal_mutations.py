# /// script
# requires-python = ">=3.11"
# ///
"""Check that only a specific failure on top of a passing normal check counts as detection."""

import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if __name__ == '__main__':
    sys.dont_write_bytecode = True

from formal_contract import read
from formal_coverage import report
from formal_guard import regressions
from formal_mutations import summarize
from test_formal_workspace import ci_checkout


SCRIPT = Path(__file__).with_name('formal_coverage.py').resolve()
SCENARIO = 'orders.md:SCN-1'
DATA = {'revision': 'v2', 'check_policy': {'model': {'kind': 'model'}, 'race': {'kind': 'model'},
                                          'prop': {'kind': 'test'}}, 'rules': [{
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
    if scope == 'formal':
        result['run']['workload'] = {'states': 3}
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
                    item['run']['workload'] = {'cases': 120, 'class_hits': {'duplicate-request': 10}}
                    item['test_ids'] = ['Refund.test_once']
                else:
                    item['run']['workload']['state_hits'] = {'reply-lost': 1}
                    item['run']['workload']['checked_predicates'] = ['RefundOnce']
                results[axis][check] = item
        output = report(catalog, results, adopted=tags, mutations=runs)
        self.assertEqual(output['mutations']['summary']['design']['detected'], 1)
        self.assertEqual(output['mutations']['summary']['properties']['survived'], 1)
        self.assertEqual(output['mutations']['unmet'], [])
        for axis in (output, output['properties']):
            self.assertEqual(axis['rules'][rule['id']]['status'], 'passed')

    def test_independent_mutation_protection_requires_the_original_detection(self):
        catalog = dict(DATA, mutations={'m': mutant()}, protection={'rules': [], 'scenarios': [], 'mutations': ['m']})
        results = {'revision': 'v2', 'results': {'model': normal('model')}}

        def aggregate(data, row=None):
            return report(data, results, adopted={SCENARIO: {}}, mutations=runs(m=row) if row else None)

        original = aggregate(catalog, record())
        self.assertEqual(regressions(original, original), [])
        for row, verdict in [(None, 'not_run'), (record('passed'), 'survived'),
                             (record(failure='wrong'), 'inconclusive')]:
            current = aggregate(catalog, row)
            self.assertEqual(current['mutations']['unmet'], ['m'])
            self.assertIn(verdict, regressions(original, current)[0])
        removed = aggregate(DATA)
        self.assertIn('제거', regressions(original, removed)[0])
        other = dict(catalog, mutations={'m': dict(mutant(), expected='other')})
        self.assertIn('expected', regressions(original, aggregate(other, record(failure='other')))[0])
        with self.assertRaisesRegex(ValueError, 'protection.mutations'):
            aggregate(dict(catalog, mutations={}))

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
                      runs(m={**good, 'evidence': 'ci/prop.log'}),
                      runs(m={**good, 'log_hash': 'abc'}), runs(m={**good, 'log_hash': 'A' * 64}),
                      runs(m={**record('not_run'), 'log_hash': '0' * 64})):
            with self.subTest(runs=value), self.assertRaises(ValueError):
                summarize({'m': mutant()}, value, make_report())

    def test_one_artifact_cannot_prove_two_mutants(self):
        with self.assertRaises(ValueError):
            summarize({'a': mutant(), 'b': mutant()}, runs(a=record(), b=record()), make_report())

    def test_cli_accepts_a_protected_detection_only_with_its_own_unchanged_log(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as elsewhere:
            root = Path(tmp)

            def write(name, value):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())
                return path

            def digest(path):
                return hashlib.sha256(path.read_bytes()).hexdigest()

            rule = {'id': 'refund', 'description': '중복 환불 금지', 'source': 'orders:cancel', 'scenarios': [],
                    'basis': 'contract', 'coverage': 'direct', 'checks': ['model']}
            inventory = write('formal-coverage.json', {
                'revision': 'v2', 'check_policy': {'model': {'kind': 'model'}}, 'rules': [rule],
                'mutations': {'m': mutant(), 'other': mutant()},
                'protection': {'rules': [], 'scenarios': [], 'mutations': ['m']}})
            model = write('logs/model.log', b'2 states')
            log = write('logs/m.log', b'Invariant NoDoubleRefund')
            outside = Path(elsewhere) / 'm.log'
            outside.write_bytes(log.read_bytes())
            identity = {'id': 'run-model', 'input_hash': '1' * 64, 'log_hash': digest(model)}
            passed = normal('model')
            passed.update(evidence='logs/model.log')
            passed['run'].update(identity)
            env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
            ci = ci_checkout(root, env)
            binding = {'revision': 'v2', 'inventory_hash': digest(inventory), 'ci': ci}
            run = write('results.json', {**binding, 'results': {'model': passed}})
            good = dict(record(), evidence='logs/m.log', log_hash=digest(log))
            other = dict(record(), evidence='ci/remote.log')

            def cli(expected, *args):
                proc = subprocess.run([sys.executable, SCRIPT, '--results', run, '--expected-runs',
                                       'expected.json', '--strict', *args], cwd=root, env=env, capture_output=True)
                self.assertEqual(proc.returncode, expected, proc.stderr)

            def judge(expected, *args, **records):
                mutations = write('mutations.json', dict(runs(**records), ci=ci))
                write('expected.json', {**binding, 'checks': {'model': identity},
                                        'result_hashes': [digest(run)], 'mutations_hash': digest(mutations)})
                cli(expected, '--mutations', 'mutations.json', *args)

            judge(0, m=good, other=other)
            judge(2, m={k: v for k, v in good.items() if k != 'log_hash'})
            judge(2, m=dict(good, log_hash='0' * 64))
            for evidence in (str(log), os.path.relpath(outside, root), 'logs/missing.log'):
                with self.subTest(evidence=evidence):
                    judge(2, m=dict(good, evidence=evidence))
            judge(2, m=dict(good, evidence='logs/../logs/model.log', log_hash=digest(model)))
            judge(2, m=good, other=dict(other, evidence='./logs/m.log'))
            os.link(log, root / 'logs/link.log')
            judge(2, m=good, other=dict(other, evidence='logs/link.log'))
            (root / 'logs/link.log').unlink()

            judge(2, '--output', './logs/m.log', m=good)
            judge(2, '--output', 'logs/model.log', m=good)
            self.assertEqual((log.read_bytes(), model.read_bytes()), (b'Invariant NoDoubleRefund', b'2 states'))

            judge(1, m=dict(record('not_run'), evidence='logs/missing.log'))
            write('expected.json', {**binding, 'checks': {'model': identity}, 'result_hashes': [digest(run)]})
            cli(1)
            log.write_bytes(b'changed')
            judge(2, m=good)


if __name__ == '__main__':
    unittest.main()
