# /// script
# requires-python = ">=3.11"
# ///
"""Check that only a specific failure on top of a passing normal check counts as detection."""

import contextlib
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
from formal_coverage import report, verify_evidence_files
from formal_guard import regressions
from formal_mutations import execution_header, summarize
from test_formal_workspace import ci_checkout


SCRIPT = Path(__file__).with_name('formal_coverage.py').resolve()
SCENARIO = 'orders.md:SCN-1'
# The one predicate or test of each check that can report its failure.
WITNESS = {'model': 'NoDoubleRefund', 'prop': 'Refund.test_once', 'unit': 'Refund.test_unit'}
DATA = {'revision': 'v2', 'check_policy': {
    'model': {'kind': 'model', 'required_predicates': [WITNESS['model']]}, 'race': {'kind': 'model'},
    'prop': {'kind': 'test', 'test_ids': [WITNESS['prop']]}}, 'rules': [{
    'id': 'refund', 'description': '중복 환불 금지', 'source': 'orders:cancel', 'scenarios': [SCENARIO],
    'coverage': 'direct', 'checks': ['model', 'race'],
    'properties': {'coverage': 'direct', 'checks': ['prop']},
    'boundaries': [{'id': 'timeout', 'description': '응답 유실', 'coverage': 'direct', 'checks': ['model'],
                    'properties': {'coverage': 'direct', 'checks': ['prop']}}],
}]}


def input_hash(check):
    return hashlib.sha256(check.encode()).hexdigest()


def normal(check, status='passed', scope='formal', origin='executed'):
    result = dict(status=status, evidence=f'ci/{check}.log', collected=1, executed=int(status != 'not_run'),
                  skipped=0, run=dict(id=f'run-{check}', at='2026-01-01T00:00:00Z', revision='v2', scope=scope,
                                      origin=origin, observed=True, input_hash=input_hash(check), log_hash='log'))
    if scope == 'formal':
        result['run']['workload'] = {'states': 3}
        if check in WITNESS:
            result['run']['workload']['checked_predicates'] = [WITNESS[check]]
    elif check in WITNESS:
        result['test_ids'] = [WITNESS[check]]
    if status == 'not_run':
        result['reason'] = 'filtered'
    return result


def make_report(design=None, properties=None):
    results = {'revision': 'v2',
               'results': {'model': normal('model')} if design is None else design,
               'properties': {'prop': normal('prop', scope='properties')} if properties is None else properties}
    return report(dict(DATA, check_policy=DATA['check_policy'].copy()), results, adopted={SCENARIO: {}})


def mutant(axis='design', target='refund', check='model'):
    return {'axis': axis, 'target': target, 'check': check,
            'description': '멱등 키 검사 제거', 'expected': 'Invariant NoDoubleRefund'}


def record(status='failed', check='model', name='m', failure='Invariant NoDoubleRefund'):
    row = {'status': status, 'evidence': f'ci/mutants/{name}.log', 'check': check, 'baseline_run': f'run-{check}',
           'baseline_input_hash': input_hash(check)}
    if status != 'not_run':
        row['mutant_hash'] = input_hash('mutant-' + check)
        row['execution_id'] = f'trial-{name}'
        row['log_hash'] = input_hash(name)
    if status == 'failed':
        row['failure'] = failure
        if check in WITNESS:
            row['failed_id'] = WITNESS[check]
    return row


def runs(**records):
    return {'revision': 'v2', 'run_id': 'injection-1', 'mutations': records}


def log_bytes(row, key='m', number=1, body=b'Invariant NoDoubleRefund', **changes):
    header = execution_header('injection-1', row['execution_id'], key, number, row['check'], row['mutant_hash'],
                              row.get('failure'), row.get('failed_id'))
    return json.dumps({**header, **changes}).encode() + b'\n' + body


class DetectionCostTest(unittest.TestCase):
    def setUp(self):
        self.base = make_report()
        self.base['check_policy'].update(
            prop={'kind': 'generated', 'test_ids': [WITNESS['prop']]},
            unit={'kind': 'test', 'test_ids': [WITNESS['unit']], 'timeout_seconds': 1})
        self.base['properties']['rules']['refund']['checks'] = ['prop', 'unit']
        self.base['properties']['results']['unit'] = normal('unit', scope='properties')
        self.base['properties']['results']['unit']['run']['duration_ms'] = 10
        self.spec = dict(mutant('properties', 'refund', 'prop'), unit_check='unit')

    def pair(self, key, unit='failed', generated='failed', number=1, durations=(4, 8)):
        fingerprint = hashlib.sha256(key.encode()).hexdigest()

        def attempt(check, status, duration):
            row = record(status, check, f'{key}-{check}-{number}')
            return dict(row, duration_ns=duration, log_hash='a' * 64, mutant_hash=fingerprint)

        return dict(attempt('prop', generated, durations[1]), unit=attempt('unit', unit, durations[0]))

    def compare(self, **rows):
        return summarize(dict.fromkeys(rows, self.spec), runs(**rows), self.base)['comparison']

    def repeated(self, *rounds, declared=None, keys=('a',)):
        order = ['unit_first', 'generated_first'] * 3
        value = dict(runs(**rounds[0]), rounds=order[:declared or len(rounds)], repeats=list(rounds[1:]))
        return summarize(dict.fromkeys(keys, self.spec), value, self.base)

    def test_odd_rounds_take_the_median_of_round_totals_with_misses_under_one_budget(self):
        # (unit, generated) nanoseconds of defects a and b. The unit test misses b and round 3 is an outlier.
        measured = [((4, 8), (4, 8)), ((6, 5), (6, 5)), ((500, 7), (500, 7))]
        rounds = [{'a': self.pair('a', number=number, durations=a),
                   'b': self.pair('b', unit='passed', number=number, durations=b)}
                  for number, (a, b) in enumerate(measured, 1)]
        costs = self.repeated(*rounds, keys=('a', 'b'))['comparison']
        self.assertEqual((costs['both'], costs['generated_only'], costs['incomplete'], costs['mixed']),
                         (['a'], ['b'], [], []))
        self.assertEqual(costs['budget_ns'], 12)
        self.assertEqual(costs['unit'], {'duration_ns': 12, 'detected': 1, 'within_budget': 1,
                                         'ns_per_detection': 12})
        self.assertEqual(costs['generated'], {'duration_ns': 14, 'detected': 2, 'within_budget': 1,
                                              'ns_per_detection': 7})
        self.assertEqual([row['order'] for row in costs['rounds']], ['unit_first', 'generated_first', 'unit_first'])
        self.assertEqual([(row['unit']['duration_ns'], row['unit']['within_budget'],
                           row['generated']['duration_ns'], row['generated']['within_budget'])
                          for row in costs['rounds']], [(8, 1, 16, 1), (12, 1, 10, 2), (1000, 0, 14, 1)])

    def test_even_rounds_average_the_two_middle_values(self):
        rounds = [{'a': self.pair('a', number=number, durations=(unit, 8))}
                  for number, unit in enumerate((4, 100, 6, 10), 1)]
        costs = self.repeated(*rounds)['comparison']
        self.assertEqual(costs['budget_ns'], 8)
        self.assertEqual(costs['unit'], {'duration_ns': 8, 'detected': 1, 'within_budget': 0.5,
                                         'ns_per_detection': 8})
        misses = [{'a': self.pair('a', 'passed', 'passed', number)} for number in (5, 6)]
        costs = self.repeated(*misses)['comparison']
        self.assertEqual(costs['neither'], ['a'])
        self.assertIsNone(costs['unit']['ns_per_detection'])

    def test_missing_unmatched_or_disagreeing_rounds_give_no_median(self):
        def rows(number, *keys, **changes):
            return {key: self.pair(key, number=number, **changes) for key in keys}

        first, second, third = (rows(number, 'a', 'b') for number in (1, 2, 3))
        one_sided = dict(third, a={k: v for k, v in third['a'].items() if k != 'unit'})
        other_failure = dict(third, a=dict(third['a'], unit=dict(third['a']['unit'], failure='different')))
        skipped = dict(third, a=dict(third['a'], unit=record('not_run', 'unit')))
        cases = {
            'declared round without results': ([first, second], ['a', 'b'], []),
            'defect absent from a round': ([first, second, rows(3, 'b')], ['a'], []),
            'one side absent': ([first, second, one_sided], ['a'], []),
            'side not run': ([first, second, skipped], ['a'], []),
            'unrelated failure': ([first, second, other_failure], ['a'], []),
            'detection differs between rounds': (
                [first, second, {**rows(3, 'b'), **rows(3, 'a', generated='passed')}], ['a'], ['a']),
        }
        for name, (rounds, incomplete, mixed) in cases.items():
            with self.subTest(name):
                costs = self.repeated(*rounds, declared=3, keys=('a', 'b'))['comparison']
                self.assertEqual((costs['incomplete'], costs['mixed']), (incomplete, mixed))
                self.assertEqual((costs['budget_ns'], costs['unit'], costs['generated']), (None, None, None))
                self.assertEqual([(row['unit'], row['generated']) for row in costs['rounds']], [(None, None)] * 3)

    def test_optional_comparison_identifies_each_failure_without_protecting_the_defect(self):
        row = self.pair('a')

        def judge(item):
            output = summarize({'a': self.spec}, runs(a=item), self.base)
            self.assertNotIn('unmet', output)
            attempt, costs = output['items']['a'], output['comparison']
            if costs['incomplete']:
                self.assertEqual((costs['budget_ns'], costs['unit'], costs['generated']), (None, None, None))
            return attempt['unit']['verdict'], attempt['verdict'], costs['budget_ns']

        def reporting(side, failed_id):
            attempt = dict(row['unit'] if side == 'unit' else row, failed_id=failed_id)
            if failed_id is None:
                del attempt['failed_id']
            return dict(row, unit=attempt) if side == 'unit' else attempt

        complete = ('detected', 'detected', 4)
        # The single registered name of each check needs no row binding.
        self.assertEqual(judge(row), complete)
        rules = self.base['properties']['rules']['refund']
        policies = self.base['check_policy']
        for side, check in (('unit', 'unit'), ('generated', 'prop')):
            rejected = (('inconclusive', 'detected', None) if side == 'unit'
                        else ('detected', 'inconclusive', None))
            with self.subTest(side=side):
                for failed_id in (None, 'Refund.other'):
                    self.assertEqual(judge(reporting(side, failed_id)), rejected)
                single = policies[check]
                policies[check] = dict(single, test_ids=[WITNESS[check], 'Refund.other'])
                self.assertEqual(judge(row), rejected)
                rules['bindings'] = {check: [WITNESS[check]]}
                self.assertEqual(judge(row), complete)
                self.assertEqual(judge(reporting(side, 'Refund.other')), rejected)
                del rules['bindings']
                policies[check] = single

    def test_every_compared_attempt_needs_its_own_execution_identity(self):
        for row in (self.pair('a'), self.pair('a', 'passed', 'passed')):
            unit = {k: v for k, v in row['unit'].items() if k != 'execution_id'}
            generated = {k: v for k, v in row.items() if k != 'execution_id'}
            for item in (generated, dict(row, unit=unit)):
                with self.subTest(item=item), self.assertRaisesRegex(ValueError, 'execution_id'):
                    self.compare(a=item)
            with self.assertRaisesRegex(ValueError, '중복된 execution_id'):
                self.compare(a=dict(row, unit=dict(row['unit'], execution_id=row['execution_id'])))
            value = runs(a=row)
            del value['run_id']
            with self.assertRaisesRegex(ValueError, 'run_id'):
                summarize({'a': self.spec}, value, self.base)

    def protected_report(self, value, mutations=None):
        data = copy.deepcopy(DATA)
        data['check_policy'].update(self.base['check_policy'])
        data['rules'][0]['properties']['checks'].append('unit')
        if mutations is None:
            mutations = {'m': self.spec}
        data.update(mutations=mutations, protection={'rules': [], 'scenarios': [], 'mutations': list(mutations)})
        checks = self.base['properties']['results']
        checks['prop']['run']['workload'] = {'cases': 1}
        results = {'revision': 'v2', 'results': {}, 'properties': checks}
        return report(data, results, adopted={SCENARIO: {}}, mutations=value)

    def test_paired_cost_measurement_cannot_lower_the_required_detection_count(self):
        spec = {'m': dict(self.spec, min_rounds=3)}
        first = runs(m=self.pair('m'))
        single = self.protected_report(first, spec)['mutations']
        self.assertEqual(single['comparison']['both'], ['m'])
        self.assertEqual(single['unmet'], ['m'])
        repeats = [{'m': self.pair('m', number=number)} for number in (2, 3)]
        complete = dict(first, rounds=['unit_first', 'generated_first', 'unit_first'], repeats=repeats)
        self.assertEqual(self.protected_report(complete, spec)['mutations']['unmet'], [])

    def test_repeats_cannot_rescue_a_missed_first_detection(self):
        repeats = [{'m': self.pair('m', number=number)} for number in (2, 3)]
        for first, verdict in ((self.pair('m', generated='passed'), 'survived'), (None, 'not_run')):
            with self.subTest(verdict=verdict):
                value = dict(runs(**({'m': first} if first else {})), repeats=repeats,
                             rounds=['unit_first', 'generated_first', 'unit_first'])
                output = self.protected_report(value)['mutations']
                self.assertEqual(output['items']['m']['verdict'], verdict)
                self.assertEqual(output['summary']['properties']['detected'], 0)
                self.assertEqual(output['summary']['properties']['total'], 1)
                self.assertEqual(output['unmet'], ['m'])
                self.assertEqual(output['comparison']['incomplete'], ['m'])

    def test_protected_detection_requires_every_declared_primary_attempt_not_the_unit_comparator(self):
        first = runs(m=self.pair('m'))
        baseline = self.protected_report(first)
        second = self.pair('m', number=2)
        third = {'m': self.pair('m', number=3)}
        cases = [
            ([{'m': second}, third], []),
            ([{'m': self.pair('m', number=2, unit='passed')}, third], []),
            ([{'m': self.pair('m', number=2, generated='passed')}, third], [2]),
            ([{'m': dict(second, failure='unrelated')}, third], [2]),
            ([{'m': record('not_run', 'prop')}, third], [2]),
            ([{}], [2, 3]),
        ]
        for repeats, missed in cases:
            with self.subTest(repeats=repeats):
                current = self.protected_report(dict(first, rounds=['unit_first', 'generated_first', 'unit_first'],
                                                     repeats=repeats))
                mutations = current['mutations']
                self.assertEqual(mutations['summary']['properties']['detected'], 1)
                self.assertEqual(mutations['items']['m']['unmet_rounds'], missed)
                self.assertEqual(mutations['unmet'], ['m'] if missed else [])
                problems = regressions(baseline, current)
                if missed:
                    self.assertIn(f'회차 {missed}', problems[0])
                else:
                    self.assertEqual(problems, [])

    def test_forged_or_unfixed_repeats_are_rejected(self):
        first, second = {'a': self.pair('a')}, self.pair('a', number=2)
        other = 'b' * 64
        changed = dict(second, mutant_hash=other, unit=dict(second['unit'], mutant_hash=other))
        invalid = [changed]
        for change in ({'check': 'race'}, {'baseline_run': 'run-old'}, {'baseline_input_hash': input_hash('other')},
                       {'evidence': first['a']['evidence']}, {'evidence': second['evidence']},
                       {'duration_ns': 1_000_000_001}, {'log_hash': 'bad'}):
            invalid.append(dict(second, unit={**second['unit'], **change}))
        invalid += [{k: v for k, v in second.items() if k != field}
                    for field in ('log_hash', 'duration_ns', 'mutant_hash', 'execution_id')]
        invalid.append(None)
        for row in invalid:
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.repeated(first, {'a': row})

        catalog = {'a': self.spec, 'plain': mutant('properties', 'refund', 'prop')}
        good = dict(runs(**first), rounds=['unit_first', 'generated_first'], repeats=[{'a': second}])
        summarize(catalog, good, self.base)
        for change in ({'rounds': ['unit_first']}, {'rounds': ['unit_first', 'random']}, {'rounds': 2},
                       {'repeats': {}}, {'repeats': [None]}, {'repeats': [{'a': second}, {}]},
                       {'rounds': ['unit_first', 'check_only']}, {'repeats': [{'unknown': second}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                summarize(catalog, {**good, **change}, self.base)
        with self.assertRaisesRegex(ValueError, 'rounds'):
            summarize(catalog, {key: value for key, value in good.items() if key != 'rounds'}, self.base)

    def test_unpaired_protected_repeat_blocks_completion_but_not_a_stable_cost_comparison(self):
        catalog = {'a': self.spec, 'plain': mutant('properties', 'refund', 'prop')}
        first = runs(a=self.pair('a'), plain=record(check='prop', name='first'))
        baseline = self.protected_report(first, catalog)
        for status in ('failed', 'passed', None):
            with self.subTest(status=status):
                second = {'a': self.pair('a', number=2)}
                if status:
                    second['plain'] = record(status, 'prop', 'second')
                batch = dict(first, rounds=['unit_first', 'generated_first'], repeats=[second])
                current = self.protected_report(batch, catalog)
                output = current['mutations']
                self.assertEqual(output['comparison']['total'], 1)
                self.assertEqual(output['comparison']['both'], ['a'])
                self.assertEqual(output['comparison']['generated']['detected'], 1)
                if status == 'failed':
                    self.assertEqual(output['unmet'], [])
                    self.assertEqual(regressions(baseline, current), [])
                else:
                    self.assertEqual(output['unmet'], ['plain'])
                    self.assertEqual(output['items']['plain']['unmet_rounds'], [2])
                    self.assertIn('변형 plain: 필수 결함을 검출하지 못한 회차 [2]', regressions(baseline, current))

    def test_identical_output_needs_independent_executions_bound_to_round_and_check(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            first, second = self.pair('m'), self.pair('m', number=2)
            batch = dict(runs(m=first), rounds=['unit_first', 'generated_first'], repeats=[{'m': second}])

            def save(row, raw):
                path = Path(row['evidence'])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
                row['log_hash'] = hashlib.sha256(raw).hexdigest()

            def verify():
                result = self.protected_report(batch)
                verify_evidence_files(result, batch, Path('summary.json'))
                return result['mutations']

            for number, pair in enumerate((first, second), 1):
                for row in (pair, pair['unit']):
                    save(row, log_bytes(row, number=number))
            result = verify()
            self.assertEqual(result['unmet'], [])
            self.assertEqual(result['comparison']['both'], ['m'])
            # A different path and a fresh JSON execution_id do not authenticate a copied log.
            save(second, Path(first['evidence']).read_bytes())
            with self.assertRaisesRegex(ValueError, '로그의 실행 정보'):
                verify()
            # Even a matching header cannot make one execution count twice.
            trial = second['execution_id']
            for source in (first, second['unit']):
                second['execution_id'] = source['execution_id']
                save(second, log_bytes(second, number=2))
                with self.assertRaisesRegex(ValueError, '중복된 execution_id'):
                    verify()
            second['execution_id'] = trial
            for change in ({'run_id': 'old'}, {'round': 1}, {'round': 2.0}, {'mutation': 'other'},
                           {'check': 'unit'}, {'mutant_hash': '0' * 64}, {'execution_id': 'other'},
                           {'failure': 'other'}, {'failed_id': 'other'}, {'body': b''}):
                save(second, log_bytes(second, number=2, **change))
                with self.subTest(change=change), self.assertRaises(ValueError):
                    verify()
            save(second, log_bytes(second, number=2))
            for row in (first, first['unit'], second, second['unit']):
                trial = row.pop('execution_id')
                with self.assertRaisesRegex(ValueError, 'execution_id'):
                    verify()
                row['execution_id'] = trial
            del batch['run_id']
            with self.assertRaisesRegex(ValueError, 'run_id'):
                verify()

    def test_every_round_of_an_optional_comparison_needs_its_own_identified_log(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            def save(row, raw):
                path = Path(row['evidence'])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
                row['log_hash'] = hashlib.sha256(raw).hexdigest()

            rounds = [{'a': self.pair('a', number=number)} for number in (1, 2)]
            for number, records in enumerate(rounds, 1):
                for row in (records['a'], records['a']['unit']):
                    save(row, log_bytes(row, 'a', number))
            value = dict(runs(**rounds[0]), rounds=['unit_first', 'generated_first'], repeats=rounds[1:])

            def verify():
                output = summarize({'a': self.spec}, value, self.base)
                result = dict(self.base, protection={'mutations': []}, mutations=output, test_results=None)
                verify_evidence_files(result, value, Path('summary.json'))

            verify()
            repeat = rounds[1]['a']['unit']
            path = Path(repeat['evidence'])
            path.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, '지문 불일치'):
                verify()
            # The log of a compared attempt binds its failing test as well.
            save(repeat, log_bytes(repeat, 'a', 2, failed_id='Refund.other'))
            with self.assertRaisesRegex(ValueError, '로그의 실행 정보'):
                verify()
            # The same file under another spelling or name cannot stand for a second round.
            original = rounds[0]['a']['unit']
            path.unlink()
            os.link(original['evidence'], path)
            repeat['log_hash'] = original['log_hash']
            with self.assertRaisesRegex(ValueError, '로그의 실행 정보'):
                verify()
            repeat['evidence'] = './' + original['evidence']
            with self.assertRaisesRegex(ValueError, '로그의 실행 정보'):
                verify()
            with self.assertRaisesRegex(ValueError, '덮어쓸 수 없습니다'):
                verify_evidence_files(dict(self.base, protection={'mutations': []}, test_results=None),
                                      value, Path(rounds[1]['a']['evidence']))

    def test_equal_budget_includes_misses_and_counts_only_completed_commands_in_id_order(self):
        costs = self.compare(d=self.pair('d'), c=self.pair('c', generated='passed'),
                             b=self.pair('b', unit='passed'), a=self.pair('a', 'passed', 'passed'))
        self.assertEqual((costs['neither'], costs['generated_only'], costs['unit_only'], costs['both']),
                         (['a'], ['b'], ['c'], ['d']))
        self.assertEqual(costs['budget_ns'], 16)
        self.assertEqual(costs['unit'], {'duration_ns': 16, 'detected': 2, 'ns_per_detection': 8, 'within_budget': 2})
        self.assertEqual(costs['generated'], {'duration_ns': 32, 'detected': 2, 'ns_per_detection': 16,
                                             'within_budget': 1})

    def test_partial_pairs_or_unrelated_errors_cannot_improve_the_comparison(self):
        row = self.pair('bad')
        for unit in (None, record('not_run', 'unit'), dict(row['unit'], failure='different')):
            item = dict(row)
            if unit is None:
                del item['unit']
            else:
                item['unit'] = unit
            costs = self.compare(good=self.pair('good'), bad=item)
            self.assertEqual(costs['incomplete'], ['bad'])
            self.assertIsNone(costs['budget_ns'])
            self.assertIsNone(costs['unit'])
            self.assertIsNone(costs['generated'])
        self.base['properties']['results']['unit']['status'] = 'failed'
        self.assertEqual(self.compare(bad=row)['incomplete'], ['bad'])

    def test_shared_batch_run_id_does_not_let_records_trade_checks_or_inputs(self):
        results = self.base['properties']['results']
        for check in ('prop', 'unit'):
            results[check]['run']['id'] = 'batch'
        for same_inputs in (False, True):
            if same_inputs:
                results['unit']['run']['input_hash'] = results['prop']['run']['input_hash']
            row = self.pair('a')
            row['baseline_run'] = row['unit']['baseline_run'] = 'batch'
            row['unit']['baseline_input_hash'] = results['unit']['run']['input_hash']
            unit = summarize({'a': self.spec}, runs(a=row), self.base)['items']['a']['unit']
            self.assertEqual((unit['verdict'], unit['check'], unit['baseline_run'], unit['baseline_input_hash']),
                             ('detected', 'unit', 'batch', results['unit']['run']['input_hash']))

            primary = {key: value for key, value in row.items() if key != 'unit'}
            with self.subTest(same_inputs=same_inputs, swapped=True), self.assertRaisesRegex(ValueError, 'check'):
                self.compare(a=dict(row['unit'], unit=primary))
            for side, record_ in (('primary', primary), ('unit', row['unit'])):
                omitted = [{k: v for k, v in record_.items() if k != field}
                           for field in ('check', 'baseline_input_hash')]
                wrong = [dict(record_, check='race'), dict(record_, baseline_input_hash=input_hash('other')),
                         dict(record_, baseline_input_hash=record_['baseline_input_hash'].upper())]
                for changed in (*omitted, *wrong):
                    item = dict(changed, unit=row['unit']) if side == 'primary' else dict(row, unit=changed)
                    with self.subTest(same_inputs=same_inputs, side=side, record=changed), \
                            self.assertRaises(ValueError):
                        self.compare(a=item)

    def test_unit_detection_cannot_satisfy_a_protected_generated_check(self):
        data = copy.deepcopy(DATA)
        data['check_policy'].update(self.base['check_policy'])
        data['rules'][0]['properties']['checks'].append('unit')
        data.update(mutations={'m': self.spec}, protection={'rules': [], 'scenarios': [], 'mutations': ['m']})
        checks = self.base['properties']['results']
        checks['prop']['run']['workload'] = {'cases': 1}
        output = report(data, {'revision': 'v2', 'results': {}, 'properties': checks}, adopted={SCENARIO: {}},
                        mutations=runs(m=self.pair('m', generated='passed')))
        self.assertEqual(output['mutations']['unmet'], ['m'])

    def test_reject_noncomparable_inputs_and_invalid_measurements(self):
        row = self.pair('a')
        for spec in (dict(self.spec, target='refund/timeout'), dict(self.spec, unit_check='prop'),
                     dict(self.spec, check='unit'), dict(mutant(), unit_check='race')):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                summarize({'a': spec}, None, self.base)
        for change in ({'mutant_hash': 'b' * 64}, {'baseline_run': 'run-prop'}, {'evidence': row['evidence']},
                       {'duration_ns': 0}, {'duration_ns': -1}, {'duration_ns': 0.5}, {'duration_ns': True},
                       {'duration_ns': 1_000_000_001}, {'log_hash': 'bad'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.compare(a=dict(row, unit={**row['unit'], **change}))
        for field in ('log_hash', 'duration_ns', 'mutant_hash'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.compare(a={k: v for k, v in row.items() if k != field})
        other = self.pair('b')
        other['mutant_hash'] = other['unit']['mutant_hash'] = row['mutant_hash']
        with self.assertRaisesRegex(ValueError, '중복'):
            self.compare(a=row, b=other)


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
                if check == 'orders/refund-unit':
                    item['test_ids'] = ['Refund.test_repeated_order']
                elif scope == 'properties':
                    item.update(collected=2, executed=2, test_ids=['Refund.test_once', 'Refund.test_retry'])
                    item['run']['workload'] = {
                        'cases': 100, 'max_sequence': 2, 'class_hits': {'duplicate-request': 10},
                        'test_cases': {'Refund.test_once': 90, 'Refund.test_retry': 10},
                        'test_class_hits': {'Refund.test_once': {'duplicate-request': 0},
                                            'Refund.test_retry': {'duplicate-request': 10}}}
                else:
                    item['run']['workload']['depth'] = 3
                    item['run']['workload']['state_hits'] = {'reply-lost': 1}
                    item['run']['workload']['checked_predicates'] = ['RefundOnce']
                    if 'review_inputs' in catalog['check_policy'][check]:
                        item['run'].update(duration_ms=15, review_hash=input_hash('check.py'))
                results[axis][check] = item
        output = report(catalog, results, adopted=tags, mutations=runs)
        self.assertEqual(output['mutations']['summary']['design']['detected'], 1)
        self.assertEqual(output['mutations']['summary']['properties']['survived'], 1)
        comparison = output['mutations']['comparison']
        self.assertEqual(comparison['unit_only'], ['remove-refund-check'])
        self.assertIsNone(comparison['generated']['ns_per_detection'])
        self.assertEqual(comparison['unit']['within_budget'], 1)
        self.assertEqual(output['mutations']['unmet'], [])
        for axis in (output, output['properties']):
            self.assertEqual(axis['rules'][rule['id']]['status'], 'passed')

    def test_protected_failure_counts_only_with_the_failing_id_bound_to_its_target(self):
        base = make_report()
        base['protection']['mutations'] = ['m']

        def judge(second):
            batch = dict(runs(m=record()), rounds=['check_only'] * 2, repeats=[{'m': second}])
            return summarize({'m': mutant()}, batch, base)

        good = record(name='second')
        unnamed = {key: value for key, value in good.items() if key != 'failed_id'}
        for row, unmet in ((good, []), (unnamed, ['m']), (dict(good, failed_id='Other'), ['m'])):
            with self.subTest(row=row):
                self.assertEqual(judge(row)['unmet'], unmet)
        # With several predicates the command alone cannot tell which one the row relies on.
        base['check_policy']['model'] = {'kind': 'model', 'required_predicates': [WITNESS['model'], 'Other']}
        self.assertEqual(judge(good)['items']['m']['verdict'], 'inconclusive')
        base['rules']['refund']['bindings'] = {'model': [WITNESS['model']]}
        self.assertEqual(judge(good)['unmet'], [])
        self.assertEqual(judge(dict(good, failed_id='Other'))['unmet'], ['m'])

    def test_optional_failure_needs_no_failing_id_but_a_reported_one_must_match(self):
        row = record()
        del row['failed_id']
        self.assertEqual(self.judge(row)['verdict'], 'detected')
        self.assertEqual(self.judge(dict(row, failed_id='Other'))['verdict'], 'inconclusive')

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

    def test_standalone_timeouts_apply_to_model_and_implementation_on_every_attempt(self):
        for spec in (mutant(), mutant('properties', 'refund', 'prop')):
            check = spec['check']
            base = make_report()
            base['protection']['mutations'] = ['m']
            base['check_policy'][check] = dict(base['check_policy'][check], timeout_seconds=1)
            first = dict(record(check=check), duration_ns=1_000_000_000)

            def repeat(status='failed', **changes):
                second = dict(record(status, check, name='second'), **changes)
                batch = dict(runs(m=first), rounds=['check_only'] * 2, repeats=[{'m': second}])
                return summarize({'m': spec}, batch, base)

            self.assertEqual(repeat(duration_ns=1_000_000_000)['unmet'], [])
            for timing in ({}, {'duration_ns': True}, {'duration_ns': 0}, {'duration_ns': 1_000_000_001},
                           {'duration_ns': 1_000_000_001, 'status': 'passed'}):
                with self.subTest(check=check, timing=timing), self.assertRaises(ValueError):
                    repeat(**timing)
            timeout = runs(m=record('not_run', check))
            self.assertEqual(summarize({'m': spec}, timeout, base)['unmet'], ['m'])

    def test_protected_standalone_model_and_implementation_need_every_round(self):
        catalog = dict(DATA, mutations={'m': mutant(), 'p': mutant('properties', 'refund', 'prop')},
                       protection={'rules': [], 'scenarios': [], 'mutations': ['m', 'p']})
        results = {'revision': 'v2', 'results': {'model': normal('model')},
                   'properties': {'prop': normal('prop', scope='properties')}}
        first = runs(m=record(), p=record(check='prop', name='p'))
        baseline = report(catalog, results, adopted={SCENARIO: {}}, mutations=first)

        def aggregate(second):
            third = {'m': record(name='m3'), 'p': record(check='prop', name='p3')}
            repeated = dict(first, rounds=['check_only'] * 3, repeats=[second, third])
            return report(catalog, results, adopted={SCENARIO: {}}, mutations=repeated)

        good = {'m': record(name='m2'), 'p': record(check='prop', name='p2')}
        stable = aggregate(good)
        self.assertEqual(regressions(baseline, stable), [])
        self.assertNotIn('comparison', stable['mutations'])
        for key, check in (('m', 'model'), ('p', 'prop')):
            for status in ('passed', 'failed', 'not_run', None):
                second = good.copy()
                if status:
                    second[key] = record(status, check, 'other', failure='different')
                else:
                    del second[key]
                with self.subTest(key=key, status=status):
                    current = aggregate(second)
                    self.assertEqual(current['mutations']['unmet'], [key])
                    self.assertEqual(current['mutations']['items'][key]['unmet_rounds'], [2])
                    self.assertIn(f'변형 {key}: 필수 결함을 검출하지 못한 회차 [2]', regressions(baseline, current))
        with self.assertRaisesRegex(ValueError, 'baseline_run'):
            aggregate(dict(good, m=dict(good['m'], baseline_run='old')))

    def test_protected_minimum_survives_dropped_rounds_and_policy_changes(self):
        spec = dict(mutant(), min_rounds=3)
        data = dict(DATA, protection={'rules': [], 'scenarios': [], 'mutations': ['m']})
        results = {'revision': 'v2', 'results': {'model': normal('model')}}
        three = dict(runs(m=record()), rounds=['check_only'] * 3,
                     repeats=[{'m': record(name='second')}, {'m': record(name='third')}])

        def aggregate(batch, policy=spec):
            return report(dict(data, mutations={'m': policy}), results, adopted={SCENARIO: {}}, mutations=batch)

        baseline = aggregate(three)
        self.assertEqual(baseline['mutations']['unmet'], [])
        two = dict(runs(m=record()), rounds=['check_only'] * 2, repeats=three['repeats'][:1])
        for batch in (runs(m=record()), two):
            current = aggregate(batch)
            self.assertEqual(current['mutations']['unmet'], ['m'])
            self.assertIn('회차 부족', regressions(baseline, current)[0])
        for weaker in (mutant(), dict(spec, min_rounds=2)):
            self.assertIn('min_rounds 하한 축소', regressions(baseline, aggregate(three, weaker))[0])
        for invalid in (0, -1, False, 2.5, '3', None):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'min_rounds'):
                aggregate(three, dict(spec, min_rounds=invalid))
        with self.assertRaisesRegex(ValueError, 'protection.mutations'):
            report(dict(DATA, mutations={'m': spec}), results, adopted={SCENARIO: {}})

    def test_protected_identity_matches_the_current_mutant_not_the_old_version(self):
        data = dict(DATA, protection={'rules': [], 'scenarios': [], 'mutations': ['m']}, mutations={'m': mutant()})
        results = {'revision': 'v2', 'results': {'model': normal('model')}}

        def aggregate(first, second):
            batch = dict(runs(m=first), rounds=['check_only'] * 2, repeats=[{'m': second}])
            return report(data, results, adopted={SCENARIO: {}}, mutations=batch)

        first, second = record(), record(name='again')
        good = aggregate(first, second)
        other = input_hash('revised-model')
        updated = aggregate(dict(first, mutant_hash=other), dict(second, mutant_hash=other))
        self.assertEqual(regressions(good, updated), [])
        for invalid in (other, 'Z' * 64, '', None):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'mutant_hash'):
                aggregate(first, dict(second, mutant_hash=invalid))
        for index in (0, 1):
            attempts = [first.copy(), second.copy()]
            del attempts[index]['mutant_hash']
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, 'mutant_hash'):
                aggregate(*attempts)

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

    def test_record_binding_is_checked_without_a_normal_result(self):
        absent = make_report({})
        item = self.judge(record(), absent)
        self.assertEqual((item['verdict'], item['check'], item['baseline_input_hash']),
                         ('inconclusive', 'model', input_hash('model')))
        self.assertIsNone(self.judge(None, absent)['baseline_input_hash'])
        for status in ('failed', 'not_run'):
            good = record(status)
            for row in (dict(good, check='race'), dict(good, baseline_input_hash='inputs'),
                        {k: v for k, v in good.items() if k != 'check'},
                        {k: v for k, v in good.items() if k != 'baseline_input_hash'}):
                with self.subTest(row=row), self.assertRaises(ValueError):
                    self.judge(row, absent)
        with self.assertRaisesRegex(ValueError, 'baseline_input_hash'):
            self.judge(dict(record('not_run'), baseline_input_hash=input_hash('other')))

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
                      runs(m={**record('passed'), 'failed_id': 'x'}), runs(m={**good, 'failed_id': ''}),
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
                'revision': 'v2', 'check_policy': {'model': DATA['check_policy']['model']}, 'rules': [rule],
                'mutations': {'m': mutant(), 'other': mutant()},
                'protection': {'rules': [], 'scenarios': [], 'mutations': ['m']}})
            model = write('logs/model.log', b'2 states')
            raw = log_bytes(record())
            log = write('logs/m.log', raw)
            outside = Path(elsewhere) / 'm.log'
            outside.write_bytes(log.read_bytes())
            identity = {'id': 'run-model', 'input_hash': input_hash('model'), 'log_hash': digest(model)}
            passed = normal('model')
            passed.update(evidence='logs/model.log')
            passed['run'].update(identity)
            env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
            ci = ci_checkout(root, env)
            binding = {'revision': 'v2', 'inventory_hash': digest(inventory), 'ci': ci}
            run = write('results.json', {**binding, 'results': {'model': passed}})
            good = dict(record(), evidence='logs/m.log', log_hash=digest(log))
            other = dict(record(name='other'), evidence='ci/remote.log')
            del other['execution_id']
            del other['log_hash']

            def cli(expected, *args):
                proc = subprocess.run([sys.executable, SCRIPT, '--results', run, '--expected-runs',
                                       'expected.json', '--strict', *args], cwd=root, env=env, capture_output=True)
                self.assertEqual(proc.returncode, expected, proc.stderr)

            def judge(expected, *args, **records):
                mutations = write('mutations.json', dict(runs(**records), ci=ci))
                write('expected.json', {**binding, 'checks': {'model': identity},
                                        'result_hashes': [digest(run)], 'mutations_hash': digest(mutations),
                                        'mutation_run': 'injection-1'})
                cli(expected, '--mutations', 'mutations.json', *args)

            judge(0, m=good, other=other)
            before = root / 'before.json'
            before.write_bytes((root / '.work/reports/formal-coverage/summary.json').read_bytes())
            env['FORMAL_GUARD_SHA256'] = digest(before)
            pins = read(root / 'expected.json')
            for missing in ('mutation_run', 'mutations_hash'):
                write('expected.json', {key: value for key, value in pins.items() if key != missing})
                cli(2, '--mutations', 'mutations.json')
                cli(2)
            for invalid in ('', ' ', 'injection-0', None):
                write('expected.json', dict(pins, mutation_run=invalid))
                cli(2, '--mutations', 'mutations.json', '--guard', before, '--complete')
            for invalid in (None, '', 'injection-0'):
                data = dict(runs(m=good), ci=ci, run_id=invalid)
                if invalid is None:
                    del data['run_id']
                stale = write('stale.json', data)
                write('expected.json', dict(pins, mutations_hash=digest(stale)))
                cli(2, '--mutations', stale)
            cli(2)
            missed = record('passed', name='second')
            second = write('logs/second.log', log_bytes(missed, number=2, body=b'passed'))
            missed.update(evidence='logs/second.log', log_hash=digest(second))
            repeated = write('repeated.json', dict(runs(m=good), ci=ci, rounds=['check_only'] * 2,
                                                   repeats=[{'m': missed}]))
            write('expected.json', {**binding, 'checks': {'model': identity},
                                    'result_hashes': [digest(run)], 'mutations_hash': digest(repeated),
                                    'mutation_run': 'injection-1'})
            cli(1, '--mutations', repeated)
            cli(1, '--mutations', repeated, '--guard', before, '--complete')
            with second.open('ab') as log_file:
                log_file.write(b'changed')
            cli(2, '--mutations', repeated)
            judge(2, m={k: v for k, v in good.items() if k != 'log_hash'})
            judge(2, m={k: v for k, v in good.items() if k != 'mutant_hash'})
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
            self.assertEqual((log.read_bytes(), model.read_bytes()), (raw, b'2 states'))

            judge(1, m=dict(record('not_run'), evidence='logs/missing.log'))
            write('expected.json', {**binding, 'checks': {'model': identity}, 'result_hashes': [digest(run)]})
            cli(1)
            log.write_bytes(b'changed')
            judge(2, m=good)


if __name__ == '__main__':
    unittest.main()
