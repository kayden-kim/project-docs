# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1", "markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Check rule accounting and the reporting/CI distinction."""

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

from formal_coverage import report
from test_formal_workspace import ci_checkout


SCRIPT = Path(__file__).with_name('formal_coverage.py').resolve()
ORDER = 'orders.md:SCN-1'
RETRY = 'orders.md:SCN-2'
SCREEN = 'mobile/orders.md:SCN-1'
ADOPTED = {ORDER: {'기대 결과': '한 번 환불'}}
RULE = {'id': 'refund', 'description': '중복 환불 금지', 'source': 'orders:cancel',
        'scenarios': [ORDER], 'coverage': 'direct', 'checks': ['retry', 'race']}
EDGE = {'id': 'timeout', 'description': '응답 유실', 'coverage': 'partial',
        'checks': ['retry'], 'note': '재시도 한 번만 검사'}


def evidence(status, scope='formal', revision='v2'):
    result = dict(status=status, evidence='ci/1', collected=1, executed=int(status != 'not_run'), skipped=0,
                  run=dict(id='ci-1', at='2026-01-01T00:00:00Z', revision=revision, scope=scope,
                           origin='executed', observed=True, input_hash='inputs', log_hash='log'))
    if scope == 'formal':
        result['run']['workload'] = {'states': 3}
    if status == 'not_run':
        result['reason'] = 'filtered'
    return result


PASSED = evidence('passed')
FAILED = evidence('failed')


def inventory(*rules):
    policy = {}
    for rule in rules:
        for row in (rule, *rule.get('boundaries', [])):
            policy.update({key: {'kind': 'model'} for key in row.get('checks', [])})
            policy.update({key: {'kind': 'test'} for key in row.get('properties', {}).get('checks', [])})
    return {'revision': 'v2', 'rules': list(rules), 'check_policy': policy}


def results(**checks):
    return {'revision': 'v2', 'results': checks}


class CoverageTest(unittest.TestCase):
    def test_counterexample_counts_as_covered_even_with_a_missing_check(self):
        data = inventory(dict(RULE, boundaries=[EDGE]),
                         dict(RULE, id='other', checks=['race']),
                         dict(RULE, id='unknown', coverage='unclassified', checks=[], note='확인 중'),
                         dict(RULE, id='gap', coverage='none', checks=[], note='시간을 모델링하지 않음'))
        output = report(data, results(retry=FAILED), adopted=ADOPTED)
        rules = output['summary']['rules']
        self.assertEqual(rules['direct_percent'], 50)
        self.assertEqual(rules['status'], {'passed': 0, 'failed': 1, 'not_run': 1, 'unmapped': 2})
        self.assertEqual(output['missing_results'], ['race'])
        self.assertEqual(output['summary']['boundaries']['direct_percent'], 0)
        self.assertEqual(output['boundaries']['refund/timeout']['status'], 'failed')

    def test_all_linked_checks_are_required(self):
        data = inventory(RULE)
        missing = report(data, results(retry=PASSED), adopted=ADOPTED)
        passed = report(data, results(retry=PASSED, race=PASSED), adopted=ADOPTED)
        self.assertEqual(missing['rules']['refund']['status'], 'not_run')
        self.assertEqual(passed['rules']['refund']['status'], 'passed')
        self.assertIsNone(passed['summary']['boundaries']['direct_percent'])

    def test_delta_keeps_boundary_identity_and_scope_changes(self):
        old = inventory(dict(RULE, boundaries=[EDGE]), dict(RULE, id='gone'))
        new = inventory(dict(RULE, checks=['retry']), dict(RULE, id='new', boundaries=[EDGE]))
        diff = report(new, baseline=old, adopted=ADOPTED)['comparison']
        self.assertEqual(diff['rules']['removed'], ['gone'])
        before, after = diff['rules']['changed']['refund']['checks']
        self.assertCountEqual(before, ['retry', 'race'])
        self.assertEqual(after, ['retry'])
        self.assertEqual(diff['boundaries']['removed'], ['refund/timeout'])
        self.assertEqual(diff['boundaries']['added'], ['new/timeout'])

    def test_applicability_and_boundary_evidence_are_independent(self):
        na = {'coverage': 'not_applicable', 'note': '순서와 무관한 계산'}
        calculation = dict(RULE, id='amount', checks=[], **na,
                           properties={'coverage': 'direct', 'checks': ['calculate']})
        data = inventory(dict(RULE, boundaries=[dict(EDGE, properties=na)]), calculation)
        run = dict(results(retry=PASSED, race=PASSED), properties={'calculate': evidence('failed', 'properties')})
        result = report(data, run, adopted=ADOPTED)
        self.assertEqual(result['summary']['rules']['direct_percent'], 100)
        impl = result['properties']
        self.assertEqual(impl['summary']['rules']['direct_percent'], 50)
        self.assertEqual(impl['rules']['refund']['coverage'], 'unclassified')
        self.assertEqual(impl['rules']['amount']['status'], 'failed')
        self.assertIsNone(impl['summary']['boundaries']['direct_percent'])
        self.assertEqual(impl['boundaries']['refund/timeout']['status'], 'not_applicable')
        self.assertEqual(result['boundaries']['refund/timeout']['status'], 'passed')

    def test_mixed_kinds_count_rules_once_without_transferring_a_verdict(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['unit', 'more', 'gen']}),
                         dict(RULE, id='gap', checks=[], coverage='none', note='검사 없음', scenarios=[RETRY]))
        data['check_policy']['gen'] = {'kind': 'generated'}
        data['check_policy']['race'] = {'kind': 'proof', 'required_predicates': ['Once']}
        proof = evidence('passed')
        proof['run']['workload'] = {'proofs': 1, 'checked_predicates': ['Once']}
        run = dict(results(race=proof), properties={'unit': evidence('passed', 'properties'),
                                                     'more': evidence('passed', 'properties'),
                                                     'gen': evidence('failed', 'properties')})
        result = report(data, run, adopted={**ADOPTED, RETRY: {}})
        self.assertEqual(result['summary']['rules']['combinations'], {'model+proof': {'direct': 1}})
        impl = result['properties']['summary']['rules']
        self.assertEqual(impl['combinations'], {'generated+test': {'direct': 1}})
        self.assertEqual(impl['by_kind'], {'test': {'linked': 1, 'passed': 1},
                                           'generated': {'linked': 1, 'failed': 1}})
        actual = result['scenario_execution']
        self.assertEqual(actual['tests'], {'not_reported': 2})
        self.assertEqual(actual['design'], {'not_run': 1, 'unmapped': 1})
        self.assertEqual(actual['properties'], {'failed': 1, 'unmapped': 1})
        self.assertEqual(actual['linked_without_checks'], [RETRY])
        self.assertEqual(result['scenarios'][RETRY]['verification']['properties']['unmapped_rows'], 1)

    def test_generated_trace_counts_current_cases_once_per_command_even_with_shared_edges(self):
        def mapped(*checks):
            return {'coverage': 'direct', 'checks': list(checks)}

        def measured(count, origin='executed'):
            result = evidence('passed', 'properties')
            result['run'].update(workload={'cases': count}, origin=origin)
            return result

        data = inventory(
            dict(RULE, scenarios=[ORDER, RETRY], properties=mapped('shared', 'fixed'),
                 boundaries=[dict(EDGE, scenarios=[RETRY], properties=mapped('edge', 'shared')),
                             dict(EDGE, id='other', properties=mapped('inherited'))]),
            dict(RULE, id='internal', scenarios=[], basis='내부 불변조건',
                 properties=mapped('math', 'shared', 'old', 'absent')))
        for name in ('shared', 'math', 'old', 'absent', 'edge', 'inherited'):
            data['check_policy'][name] = {'kind': 'generated'}
        run = dict(results(), properties={'shared': measured(15), 'math': measured(9), 'old': measured(41, 'previous'),
                                          'edge': measured(8), 'inherited': measured(6),
                                          'fixed': evidence('passed', 'properties')})
        output = report(data, run, adopted={ORDER: {}, RETRY: {}})
        trace = output['properties']['generated_trace']
        self.assertEqual(trace['rules'], ['internal', 'refund'])
        self.assertEqual(trace['boundaries'], ['refund/other', 'refund/timeout'])
        self.assertEqual(trace['scenarios'], [ORDER, RETRY])
        self.assertEqual(trace['checks']['edge']['scenarios'], [RETRY])
        self.assertEqual(trace['checks']['inherited']['scenarios'], [ORDER, RETRY])
        self.assertNotIn('fixed', trace['checks'])
        self.assertEqual((trace['measured_cases'], trace['unlinked_cases']), (38, 9))
        self.assertEqual(trace['unmeasured_checks'], ['absent', 'old'])
        self.assertIsNone(trace['checks']['old']['cases'])
        self.assertEqual(trace['checks']['math']['status'], 'passed')

    def test_scenario_completeness_does_not_confuse_gaps_with_execution(self):
        tags = ['all', 'partial', 'mixed', 'missing', 'excluded', 'unknown']
        linked = dict(RULE, scenarios=tags[:3], boundaries=[dict(EDGE, scenarios=['partial', 'mixed'])])
        gap = dict(RULE, id='gap', scenarios=['mixed', 'missing'], coverage='none', checks=[], note='실행 경로 없음')
        data = dict(inventory(linked, gap), scenario_exclusions={'excluded': '화면 표시'})
        for status in ('failed', 'passed', 'not_run'):
            result = report(data, results(retry=evidence(status), race=PASSED), adopted=dict.fromkeys(tags, {}))
            self.assertEqual(result['scenario_completeness']['design'],
                             {'all_direct': 1, 'has_partial': 1, 'has_unmapped': 1, 'no_checks': 2, 'not_applicable': 1})
            self.assertEqual(result['scenario_completeness']['properties'], {'no_checks': 5, 'not_applicable': 1})
            mixed = result['scenarios']['mixed']['verification']['design']
            self.assertEqual((mixed['completeness'], mixed['mapped_status']), ('has_unmapped', status))
            self.assertEqual(result['scenarios']['partial']['verification']['design']['completeness'], 'has_partial')
            self.assertEqual(result['scenarios']['unknown']['review'], 'unreviewed')

    def test_unprotected_proof_still_needs_the_adopted_predicate_on_either_axis(self):
        for axis in ('results', 'properties'):
            design = axis == 'results'
            data = inventory(dict(RULE, checks=['claim']) if design else
                             dict(RULE, properties={'coverage': 'direct', 'checks': ['claim']}))
            policy = data['check_policy']['claim'] = {'kind': 'proof'}
            item = evidence('passed', 'formal' if design else 'properties')
            run = results()
            run[axis] = {'claim': item}
            item['run']['workload'] = {'proofs': 1, 'checked_predicates': ['TooWeak']}
            with self.assertRaisesRegex(ValueError, 'required_predicates'):
                report(data, run, adopted=ADOPTED)
            policy['required_predicates'] = ['Once']
            with self.assertRaisesRegex(ValueError, 'Once'):
                report(data, run, adopted=ADOPTED)
            item['run']['workload']['checked_predicates'] = ['Once']
            output = report(data, run, adopted=ADOPTED)
            view = output if design else output['properties']
            self.assertEqual(view['rules']['refund']['status'], 'passed')

    def test_protected_proofs_need_the_named_claim_and_its_per_rule_binding(self):
        data = inventory(dict(RULE, checks=['proof']))
        data['protection'] = {'rules': ['refund'], 'scenarios': []}
        data['check_policy']['proof'] = policy = {'kind': 'proof'}
        item = evidence('passed')
        item['run']['workload'] = {'proofs': 2, 'checked_predicates': ['Once', 'Amount']}
        with self.assertRaisesRegex(ValueError, 'required_predicates'):
            report(data, results(proof=item), adopted=ADOPTED)
        policy['required_predicates'] = ['Once', 'Amount']
        with self.assertRaisesRegex(ValueError, 'bindings.*refund'):
            report(data, results(proof=item), adopted=ADOPTED)
        row = data['rules'][0]
        row['bindings'] = {'proof': ['Other']}
        with self.assertRaisesRegex(ValueError, 'Other'):
            report(data, results(proof=item), adopted=ADOPTED)
        row['bindings'] = {'proof': ['Once']}
        self.assertEqual(report(data, results(proof=item), adopted=ADOPTED)['rules']['refund']['status'], 'passed')
        item['run']['workload']['checked_predicates'] = ['Other', 'Amount']
        with self.assertRaisesRegex(ValueError, 'Once'):
            report(data, results(proof=item), adopted=ADOPTED)
        item['status'] = 'failed'
        self.assertEqual(report(data, results(proof=item), adopted=ADOPTED)['rules']['refund']['status'], 'failed')

    def test_rule_specific_classes_follow_the_selected_test_only(self):
        row = {'coverage': 'direct', 'checks': ['native'], 'bindings': {'native': ['retry']}}
        data = inventory(dict(RULE, properties=row))
        data['protection'] = {'rules': ['refund'], 'scenarios': []}
        data['check_policy']['native'] = {'kind': 'generated', 'test_ids': ['retry', 'cancel'],
            'required_test_classes': {'retry': {'lost': 1}, 'cancel': {'duplicate': 2}}}
        result = report(data, adopted=ADOPTED)
        self.assertEqual(result['properties']['rules']['refund']['binding_classes'],
                         {'native': {'retry': {'lost': 1}}})
        for binding in ({'other': ['retry']}, {'native': ['cancel', 'cancel']}, {'native': []}):
            row['bindings'] = binding
            with self.subTest(binding=binding), self.assertRaises(ValueError):
                report(data, adopted=ADOPTED)

    def test_property_changes_do_not_change_model_mapping(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        diff = report(data, baseline=inventory(RULE), adopted=ADOPTED)
        self.assertFalse(diff['comparison']['rules']['changed'])
        self.assertIn('refund', diff['properties']['comparison']['rules']['changed'])
        with self.assertRaises(ValueError):
            report(data, results(native=PASSED), adopted=ADOPTED)
        with self.assertRaises(ValueError):
            report(inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['race']})), adopted=ADOPTED)

    def test_reordering_checks_does_not_change_coverage(self):
        new = inventory(dict(RULE, checks=['race', 'retry']))
        diff = report(new, baseline=inventory(RULE), adopted=ADOPTED)['comparison']
        self.assertEqual(diff['rules']['changed'], {})

    def test_bad_links_and_ambiguous_inputs_fail(self):
        for invalid in [inventory(RULE, RULE), inventory(dict(RULE, boundaries=[EDGE, EDGE])),
                        inventory(dict(RULE, coverage='none', note='없음')), inventory(dict(RULE, checks=[])),
                        inventory(dict(RULE, coverage='partial')), inventory(dict(RULE, checks=['x', 'x'])),
                        inventory(dict(RULE, coverage='typo')), inventory(dict(RULE, id='a/b'))]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                report(invalid, adopted=ADOPTED)
        for invalid in [dict(results(), revision='v1'), results(unknown=PASSED),
                        results(retry={'status': 'passed'}), results(race=dict(PASSED, status='skip'))]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                report(inventory(RULE), invalid, adopted=ADOPTED)

    def test_rules_and_tests_are_many_to_many_without_inflating_totals(self):
        checkout = dict(RULE, scenarios=[ORDER, RETRY], boundaries=[dict(EDGE, scenarios=[RETRY])],
                        properties={'coverage': 'direct', 'checks': ['native']})
        data = inventory(checkout, dict(RULE, id='audit', checks=['log']))
        data['scenario_exclusions'] = {SCREEN: '문구만 확인'}
        specs = {**ADOPTED, RETRY: {}, SCREEN: {}, 'new.md:SCN-1': {}}
        tests = {'revision': 'v2', 'tests': {
            'both': dict(status='passed', evidence='ci/1', scenarios=[ORDER, RETRY]),
            'timeout': dict(status='failed', evidence='ci/2', scenarios=[RETRY]),
            'copy': {'status': 'not_run', 'evidence': 'skipped', 'scenarios': [SCREEN]}}}
        run = dict(results(retry=PASSED, race=PASSED), properties={'native': evidence('failed', 'properties')})
        output = report(data, run, adopted=specs, tests=tests)
        self.assertEqual(output['scenario_summary'], {
            'total': 4, 'linked': 2, 'not_applicable': 1, 'unreviewed': 1, 'reviewed_percent': 75})
        self.assertEqual(output['summary']['rules']['total'], 2)
        self.assertEqual(output['properties']['summary']['boundaries']['total'], 1)
        entries = output['scenarios']
        self.assertEqual(set(entries[ORDER]['rules']), {'refund', 'audit'})
        self.assertEqual(set(entries[RETRY]['rules']), {'refund', 'refund/timeout'})
        self.assertEqual(entries[RETRY]['rules']['refund/timeout']['design']['coverage'], 'partial')
        self.assertEqual(entries[ORDER]['test_status'], 'passed')
        self.assertEqual(entries[RETRY]['test_status'], 'failed')
        self.assertEqual(entries[ORDER]['rules']['refund']['design']['status'], 'passed')
        self.assertEqual(entries[ORDER]['rules']['refund']['properties']['status'], 'failed')
        self.assertEqual(entries[SCREEN]['review'], 'not_applicable')
        self.assertEqual(entries[SCREEN]['test_status'], 'not_run')
        self.assertEqual(entries['new.md:SCN-1']['test_status'], 'unmapped')
        self.assertEqual(entries['new.md:SCN-1']['review'], 'unreviewed')

    def test_bad_scenario_references_and_exclusions_cannot_disappear_from_the_denominator(self):
        legacy = {k: v for k, v in RULE.items() if k != 'scenarios'}
        for data in (inventory(dict(legacy, basis=ORDER)), inventory(dict(RULE, scenarios=[])),
                     inventory(dict(RULE, scenarios=[ORDER, ORDER])), inventory(dict(RULE, scenarios=['SCN-1'])),
                     inventory(dict(RULE, boundaries=[dict(EDGE, scenarios=[RETRY])])),
                     dict(inventory(RULE), scenario_exclusions={ORDER: '충돌'}),
                     dict(inventory(), scenario_exclusions={ORDER: ''}),
                     dict(inventory(), scenario_exclusions={RETRY: '삭제된 시나리오'})):
            with self.subTest(data=data), self.assertRaises(ValueError):
                report(data, adopted=ADOPTED)
        contract = inventory(dict(RULE, scenarios=[], basis='정산 계약 2절'))
        output = report(contract, adopted=ADOPTED)
        self.assertEqual(output['scenario_summary']['unreviewed'], 1)
        self.assertEqual(output['summary']['rules']['total'], 1)
        for tests in ({'revision': 'old', 'tests': {}},
                      {'revision': 'v2', 'tests': {'stale': dict(status='passed', evidence='ci', scenarios=[RETRY])}},
                      {'revision': 'v2', 'tests': {'empty': dict(status='passed', evidence='ci', scenarios=[])}}):
            with self.subTest(tests=tests), self.assertRaises(ValueError):
                report(contract, adopted=ADOPTED, tests=tests)

    def test_incomplete_or_misattributed_evidence_cannot_pass(self):
        data = inventory(RULE)
        for item in (dict(PASSED, collected=0, executed=0), dict(PASSED, executed=0, skipped=1),
                     dict(PASSED, run=dict(PASSED['run'], duration_ms=-1)),
                     dict(PASSED, run=dict(PASSED['run'], workload={'cases': True})),
                     dict(PASSED, run=dict(PASSED['run'], workload={'depth': -1})),
                     dict(PASSED, collected=2), dict(PASSED, executed=True), evidence('passed', 'properties-extended'),
                     evidence('passed', revision='old'), dict(PASSED, run=dict(PASSED['run'], at='yesterday')),
                     dict(PASSED, run=dict(PASSED['run'], origin='reused', observed=False)),
                     dict(FAILED, run=dict(FAILED['run'], origin='reused'))):
            with self.subTest(item=item), self.assertRaises(ValueError):
                report(data, results(retry=item, race=PASSED), adopted=ADOPTED)

    def test_policy_must_exactly_cover_both_axes_and_use_known_kinds(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        policy = data.pop('check_policy')
        with self.assertRaisesRegex(ValueError, 'check_policy'):
            report(data, adopted=ADOPTED)
        for invalid in (dict(policy, extra={'kind': 'test'}), {'retry': policy['retry']},
                        dict(policy, race={'kind': 'generated'}), dict(policy, native={'kind': 'model'}),
                        dict(policy, retry={'kind': 'test'}), dict(policy, native={'kind': 'misspelled'}),
                        dict(policy, native={'kind': 'test', 'test_ids': []}),
                        dict(policy, native={'kind': 'test', 'test_ids': ['a', 'a']})):
            with self.subTest(policy=invalid), self.assertRaisesRegex(ValueError, 'check_policy'):
                report(dict(data, check_policy=invalid), adopted=ADOPTED)

    def test_unmeasured_or_zero_kind_specific_work_cannot_pass_without_minimums(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        data['check_policy']['native'] = {'kind': 'generated'}
        data['check_policy']['race'] = {'kind': 'proof'}
        for key, scope, field in [('retry', 'formal', 'states'), ('race', 'formal', 'proofs'),
                                  ('native', 'properties', 'cases')]:
            run = results()
            item = evidence('passed', scope)
            run['results' if scope == 'formal' else scope] = {key: item}
            for workload in ({'depth_limit': 5}, {field: 0}, {field: True}):
                item['run']['workload'] = workload
                with self.subTest(key=key, workload=workload), self.assertRaisesRegex(ValueError, field):
                    report(data, run, adopted=ADOPTED)
            item['run']['workload'] = {field: 1}
            if field == 'proofs':
                data['check_policy'][key]['required_predicates'] = ['Amount']
                item['run']['workload']['checked_predicates'] = ['Amount']
            self.assertEqual(report(data, run, adopted=ADOPTED)['check_policy'][key], data['check_policy'][key])
            del item['run']['workload']
            with self.assertRaisesRegex(ValueError, field):
                report(data, run, adopted=ADOPTED)
            item['status'] = 'failed'
            output = report(data, run, adopted=ADOPTED)
            axis = output if scope == 'formal' else output['properties']
            self.assertEqual(axis['rules']['refund']['status'], 'failed')

    def test_required_model_predicates_need_independent_execution_evidence(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        policy = data['check_policy']
        for kind, check, names in [('model', 'retry', []), ('model', 'retry', ['once', 'once']),
                                   ('proof', 'retry', []), ('test', 'native', ['once'])]:
            with self.subTest(kind=kind, names=names), self.assertRaisesRegex(ValueError, 'required_predicates'):
                report(dict(data, check_policy={**policy, check: {'kind': kind, 'required_predicates': names}}),
                       adopted=ADOPTED)
        policy['retry']['required_predicates'] = ['once', 'refund']
        item = evidence('passed')
        run = results(retry=item, race=PASSED)
        for names in (None, [], ['refund', 'other'], ['once', 'once', 'refund'], ['once', 'refund', '']):
            item['run']['workload'] = {'states': 1000}
            if names is not None:
                item['run']['workload']['checked_predicates'] = names
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, 'checked_predicates'):
                report(data, run, adopted=ADOPTED)
        item['run']['workload']['checked_predicates'] = ['refund', 'other', 'once']
        self.assertEqual(report(data, run, adopted=ADOPTED)['rules']['refund']['status'], 'passed')
        self.assertEqual(report(data, results(retry=FAILED), adopted=ADOPTED)['rules']['refund']['status'], 'failed')

    def test_proof_names_must_match_proof_count_and_cover_required_claims(self):
        data = inventory(RULE)
        data['check_policy']['retry'] = {'kind': 'proof', 'required_predicates': ['once']}
        item = evidence('passed')
        run = results(retry=item, race=PASSED)
        for names in ([], ['other'], ['once', 'other']):
            item['run']['workload'] = {'proofs': 1, 'checked_predicates': names}
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, 'checked_predicates'):
                report(data, run, adopted=ADOPTED)
        item['run']['workload']['proofs'] = 2
        self.assertEqual(report(data, run, adopted=ADOPTED)['rules']['refund']['status'], 'passed')

    def test_hit_counts_cannot_invent_classes_or_hide_missed_states(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        for check, kind, spec, hits, total in [('retry', 'model', 'required_states', 'state_hits', 'states'),
                                               ('native', 'generated', 'required_classes', 'class_hits', 'cases')]:
            scope = 'formal' if kind == 'model' else 'properties'
            run = results()
            item = evidence('passed', scope)
            run['results' if scope == 'formal' else scope] = {check: item}
            for invalid in ({}, {'': 1}, {'risk': 0}, {'risk': True}, ['risk']):
                data['check_policy'][check] = {'kind': kind, spec: invalid}
                with self.subTest(spec=spec, invalid=invalid), self.assertRaisesRegex(ValueError, spec):
                    report(data, adopted=ADOPTED)
            data['check_policy'][check] = {'kind': kind, spec: {'risk': 2}}
            for observed in (None, {}, {'other': 10}, {'risk': 1}, {'risk': 11}, {'risk': -1}, {'risk': True}):
                item['run']['workload'] = {total: 10}
                if observed is not None:
                    item['run']['workload'][hits] = observed
                with self.subTest(hits=hits, observed=observed), self.assertRaisesRegex(ValueError, hits):
                    report(data, run, adopted=ADOPTED)
            # One case may satisfy several classifications; each is bounded by the total.
            item['run']['workload'][hits] = {'risk': 2, 'other': 10}
            output = report(data, run, adopted=ADOPTED)
            axis = output if scope == 'formal' else output['properties']
            self.assertEqual(axis['results'][check]['status'], 'passed')
        data['check_policy']['native'] = {'kind': 'generated', 'required_states': {'unsafe': 1}}
        with self.assertRaisesRegex(ValueError, 'required_states'):
            report(data, adopted=ADOPTED)

    def test_warnings_compare_actual_state_count_and_depth_only_on_passes(self):
        def sample(states, depth, previous=None, **extra):
            item = evidence('passed')
            item['run'].update(workload={'states': states, 'depth': depth, 'depth_limit': 20}, **extra)
            return report(inventory(RULE), results(retry=item), adopted=ADOPTED, previous_report=previous)

        before = sample(120000, 18)
        self.assertEqual(sample(300, 9, before)['exploration_warnings'], [
            {'check': 'retry', 'metric': 'states', 'before': 120000, 'after': 300},
            {'check': 'retry', 'metric': 'depth', 'before': 18, 'after': 9}])
        current = report(inventory(RULE), results(retry=PASSED), previous_report=before, adopted=ADOPTED)
        self.assertEqual(current['exploration_warnings'],
                         [{'check': 'retry', 'metric': 'states', 'before': 120000, 'after': 3}])
        self.assertEqual(current['exploration_skipped'], [{'check': 'retry', 'metric': 'depth', 'missing': 'current'}])
        self.assertEqual(sample(60001, 10, before)['exploration_warnings'], [])
        self.assertEqual(sample(1, 0, before, origin='previous')['exploration_warnings'], [])
        self.assertEqual(sample(1, 0, sample(1, 0))['exploration_warnings'], [])
        failed = report(inventory(RULE), results(retry=FAILED), adopted=ADOPTED, previous_report=before)
        self.assertEqual(failed['exploration_warnings'], [])
        with self.assertRaisesRegex(ValueError, 'source_revision'):
            sample(1, 1, source_revision='v1')

    def test_generated_warning_compares_reached_lengths_and_each_bucket_not_case_or_limit_totals(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        data['check_policy']['native'] = {'kind': 'generated'}

        def sample(length, hits, previous=None, origin='executed'):
            item = evidence('passed', 'properties')
            item['run'].update(origin=origin, workload={'cases': 1000, 'sequence_limit': 20,
                                                        'max_sequence': length, 'class_hits': hits})
            return report(data, dict(results(), properties={'native': item}), adopted=ADOPTED,
                          previous_report=previous)

        before = sample(20, {'retry': 12, 'boundary': 1, 'steady': 10, 'lost': 4})
        current = sample(2, {'retry': 6, 'boundary': 0, 'steady': 6, 'new': 2}, before)
        self.assertEqual(current['exploration_warnings'], [
            {'check': 'native', 'metric': 'max_sequence', 'before': 20, 'after': 2},
            {'check': 'native', 'metric': 'class_hits.boundary', 'before': 1, 'after': 0},
            {'check': 'native', 'metric': 'class_hits.retry', 'before': 12, 'after': 6}])
        self.assertEqual(current['exploration_skipped'], [
            {'check': 'native', 'metric': 'class_hits.lost', 'missing': 'current'},
            {'check': 'native', 'metric': 'class_hits.new', 'missing': 'previous'}])
        self.assertEqual(current['properties']['rules']['refund']['status'], 'passed')
        self.assertEqual(sample(1, {'retry': 0}, before, 'previous')['exploration_warnings'], [])
        del before['properties']['results']['native']['run']['workload']
        self.assertEqual(sample(1, {}, before)['exploration_skipped'],
                         [{'check': 'native', 'metric': 'max_sequence', 'missing': 'previous'}])

    def test_steady_totals_do_not_hide_a_lost_state_or_an_underexplored_test(self):
        data = inventory(dict(RULE, checks=['retry'], properties={'coverage': 'direct', 'checks': ['native']}))
        data['check_policy']['native'] = {'kind': 'generated', 'test_ids': ['normal', 'lost']}
        data['check_policy']['retry']['required_states'] = {'lost': 1}

        def sample(hits, lost, previous=None):
            model = evidence('passed')
            model['run']['workload'] = {'states': 300, 'state_hits': hits}
            item = dict(evidence('passed', 'properties'), collected=2, executed=2, test_ids=['normal', 'lost'])
            item['run']['workload'] = {'cases': 100, 'test_cases': {'normal': 100 - lost, 'lost': lost}}
            return report(data, dict(results(retry=model), properties={'native': item}),
                          adopted=ADOPTED, previous_report=previous)

        current = sample({'lost': 1}, 10, sample({'lost': 50, 'old': 1}, 20))
        self.assertEqual(current['exploration_warnings'], [
            {'check': 'retry', 'metric': 'state_hits.lost', 'before': 50, 'after': 1},
            {'check': 'native', 'metric': 'test_cases.lost', 'before': 20, 'after': 10}])
        self.assertEqual(current['exploration_skipped'],
                         [{'check': 'retry', 'metric': 'state_hits.old', 'missing': 'current'}])
        for axis in (current, current['properties']):
            self.assertEqual(axis['rules']['refund']['status'], 'passed')

    def test_timeout_limit_cannot_be_ignored_by_external_results(self):
        data = inventory(RULE)
        data['check_policy']['retry']['timeout_seconds'] = 1
        item = evidence('passed')
        with self.assertRaisesRegex(ValueError, '제한 시간'):
            report(data, results(retry=item), adopted=ADOPTED)
        item['run']['duration_ms'] = 1001
        with self.assertRaisesRegex(ValueError, '제한 시간'):
            report(data, results(retry=item), adopted=ADOPTED)
        item['run']['duration_ms'] = 1000
        status = report(data, results(retry=item, race=PASSED), adopted=ADOPTED)['rules']['refund']['status']
        self.assertEqual(status, 'passed')
        for seconds in (0, -1, True, 0.5, 86401):
            data['check_policy']['retry']['timeout_seconds'] = seconds
            with self.subTest(seconds=seconds), self.assertRaisesRegex(ValueError, 'timeout_seconds'):
                report(data, adopted=ADOPTED)

    def test_only_missing_historical_measurements_are_skipped(self):
        previous = report(inventory(RULE), results(retry=evidence('passed'), race=evidence('passed')), adopted=ADOPTED)
        del previous['results']['retry']['run']['workload']
        previous['results']['race']['run']['workload']['states'] = 10
        current = results(retry=evidence('passed'), race=evidence('passed'))
        output = report(inventory(RULE), current, adopted=ADOPTED, previous_report=previous)
        self.assertEqual(output['exploration_skipped'], [{'check': 'retry', 'metric': 'states', 'missing': 'previous'}])
        self.assertEqual(output['exploration_warnings'], [{'check': 'race', 'metric': 'states', 'before': 10, 'after': 3}])
        previous['results']['race']['run']['workload']['states'] = -1
        with self.assertRaisesRegex(ValueError, 'states'):
            report(inventory(RULE), current, adopted=ADOPTED, previous_report=previous)
        previous['results']['race']['run']['workload']['states'] = 10
        del current['results']['retry']['run']['workload']
        with self.assertRaisesRegex(ValueError, 'states'):
            report(inventory(RULE), current, adopted=ADOPTED, previous_report=previous)

    def test_protected_boundary_requires_declared_fixed_tests_even_for_shared_external_results(self):
        link = {'coverage': 'direct', 'checks': ['native']}
        data = inventory(dict(RULE, boundaries=[dict(EDGE, properties=link)]),
                         dict(RULE, id='other', properties=link))
        item = dict(evidence('passed', 'properties'), collected=2, executed=2, test_ids=['a', 'b'])
        run = dict(results(), properties={'native': item})
        data['protection'] = {'rules': [], 'scenarios': [ORDER]}

        def status():
            return report(data, run, adopted=ADOPTED)['properties']['boundaries']['refund/timeout']['status']

        self.assertEqual(status(), 'passed')
        data['protection']['rules'] = ['refund']
        with self.assertRaisesRegex(ValueError, 'test_ids'):
            status()
        item.update(status='failed')
        self.assertEqual(status(), 'failed')
        item.update(status='passed', collected=1, executed=1, test_ids=['a'])
        with self.assertRaisesRegex(ValueError, 'test_ids'):
            status()
        data['check_policy']['native']['test_ids'] = ['a', 'b']
        with self.assertRaisesRegex(ValueError, '누락.*b'):
            status()
        item.update(collected=2, executed=2, test_ids=['b', 'a'])
        with self.assertRaisesRegex(ValueError, 'bindings.*refund/timeout'):
            status()
        data['rules'][0]['boundaries'][0]['properties'] = dict(link, bindings={'native': ['b']})
        self.assertEqual(status(), 'passed')

    def test_single_protected_generator_cannot_substitute_another_test_at_the_same_volume(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        data['check_policy']['native'] = policy = {'kind': 'generated'}
        item = evidence('passed', 'properties')
        item['run']['workload'] = {'cases': 100}
        run = dict(results(), properties={'native': item})
        self.assertEqual(report(data, run, adopted=ADOPTED)['properties']['rules']['refund']['status'], 'passed')
        data['protection'] = {'rules': ['refund'], 'scenarios': []}
        with self.assertRaisesRegex(ValueError, 'test_ids'):
            report(data, run, adopted=ADOPTED)
        policy['test_ids'] = ['Refund.test_retry']
        item['test_ids'] = ['Refund.test_success']
        with self.assertRaisesRegex(ValueError, '누락.*test_retry'):
            report(data, run, adopted=ADOPTED)
        item['test_ids'] = ['Refund.test_retry']
        self.assertEqual(report(data, run, adopted=ADOPTED)['properties']['rules']['refund']['status'], 'passed')

    def test_review_inputs_need_a_protected_check_and_a_fingerprint_on_external_passes(self):
        data = inventory(dict(RULE, checks=['retry']))
        item = evidence('passed')
        policy = data['check_policy']['retry']
        policy['review_inputs'] = ['model.tla']

        def aggregate():
            return report(data, results(retry=item), adopted=ADOPTED)['rules']['refund']['status']

        with self.assertRaisesRegex(ValueError, 'review_inputs'):
            aggregate()
        data['protection'] = {'rules': ['refund'], 'scenarios': []}
        for paths in ([], ['model.tla'] * 2, ['../model.tla'], ['/model.tla'], ['formal-coverage.json']):
            policy['review_inputs'] = paths
            with self.subTest(paths=paths), self.assertRaisesRegex(ValueError, 'review_inputs'):
                aggregate()
        policy['review_inputs'] = ['model.tla']
        policy['required_predicates'] = ['Once']
        item['run']['workload']['checked_predicates'] = ['Once']
        with self.assertRaisesRegex(ValueError, 'review_hash'):
            aggregate()
        item['run']['review_hash'] = 'bad'
        with self.assertRaisesRegex(ValueError, 'review_hash'):
            aggregate()
        item['run']['review_hash'] = 'a' * 64
        self.assertEqual(aggregate(), 'passed')

    def test_declared_tests_need_the_complete_actual_list_not_only_totals(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        data['check_policy']['native']['test_ids'] = ['a', 'b']
        item = dict(evidence('passed', 'properties'), collected=2, executed=2)
        run = dict(results(), properties={'native': item})
        for ids in (None, ['a'], ['a', 'a'], ['a', 'c']):
            if ids is not None:
                item['test_ids'] = ids
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                report(data, run, adopted=ADOPTED)
        item['test_ids'] = ['b', 'a']
        self.assertEqual(report(data, run, adopted=ADOPTED)['properties']['rules']['refund']['status'], 'passed')

    def test_generated_case_counts_must_partition_the_measured_total_by_actual_test(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        policy = {'kind': 'generated', 'test_ids': ['normal', 'retry']}
        data['check_policy']['native'] = policy
        item = dict(evidence('passed', 'properties'), collected=2, executed=2, test_ids=['retry', 'normal'])
        run = dict(results(), properties={'native': item})
        for counts in (None, {}, {'normal': 10}, {'normal': 10, 'retry': 0}, {'normal': 9, 'other': 1},
                       {'normal': 9, 'retry': True}, {'normal': 9, 'retry': 2}, {'normal': 8, 'retry': 1}):
            item['run']['workload'] = {'cases': 10}
            if counts is not None:
                item['run']['workload']['test_cases'] = counts
            with self.subTest(counts=counts), self.assertRaisesRegex(ValueError, 'test_cases'):
                report(data, run, adopted=ADOPTED)
        item['run']['workload']['test_cases'] = {'normal': 9, 'retry': 1}
        self.assertEqual(report(data, run, adopted=ADOPTED)['properties']['rules']['refund']['status'], 'passed')
        del policy['test_ids']
        with self.assertRaisesRegex(ValueError, 'test_ids'):
            report(data, run, adopted=ADOPTED)

    def test_mandatory_classes_belong_to_the_named_generated_test(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        policy = {'kind': 'generated', 'test_ids': ['cancel', 'retry'], 'required_classes': {'lost': 20},
                  'required_test_classes': {'cancel': {'lost': 1}}}
        data['check_policy']['native'] = policy
        totals = {'cases': 40, 'test_cases': {'cancel': 20, 'retry': 20}, 'class_hits': {'duplicate': 20, 'lost': 20}}

        def collect(workload, before=None):
            item = dict(evidence('passed', 'properties'), collected=2, executed=2, test_ids=['cancel', 'retry'])
            item['run']['workload'] = workload
            return report(data, dict(results(), properties={'native': item}), adopted=ADOPTED, previous_report=before)

        cancel = {'duplicate': 20, 'lost': 1}
        split = {'cancel': cancel, 'retry': {'lost': 19}}
        valid = dict(totals, test_class_hits=split)
        invalid = [
            totals, {'cases': 40, 'test_class_hits': split}, dict(valid, test_class_hits={'cancel': cancel}),
            dict(valid, test_class_hits={'cancel': cancel, 'other': {'lost': 19}}),
            dict(valid, test_class_hits={'cancel': {'duplicate': 20}, 'retry': {'lost': 20}}),
            dict(valid, test_class_hits={'cancel': {'duplicate': 20, 'lost': 0}, 'retry': {'lost': 20}}),
            dict(valid, class_hits={'duplicate': 20, 'lost': 21}),
        ]
        for count in (-1, True, 1.5, 21):
            invalid.append(dict(valid, test_class_hits=dict(split, cancel=dict(cancel, duplicate=count)),
                                class_hits={'duplicate': 20 if count != 21 else 21, 'lost': 20}))
        for workload in invalid:
            with self.subTest(workload=workload), self.assertRaises(ValueError):
                collect(workload)

        # These labels overlap: 20 duplicate requests can include a lost reply.
        before = collect(dict(valid, test_class_hits={'cancel': dict(cancel, lost=2), 'retry': {'lost': 18}}))
        current = collect(valid, before)
        self.assertEqual(current['properties']['rules']['refund']['status'], 'passed')
        self.assertEqual(current['exploration_warnings'],
                         [{'check': 'native', 'metric': 'test_class_hits.cancel.lost', 'before': 2, 'after': 1}])

    def test_per_test_minima_must_name_registered_generated_tests(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        valid = {'kind': 'generated', 'test_ids': ['cancel'], 'required_test_classes': {'cancel': {'lost': 1}}}
        invalid = [{'kind': 'generated', 'required_test_classes': valid['required_test_classes']},
                   dict(valid, kind='test')]
        for limits in (None, {}, {'unknown': {'lost': 1}}, {'cancel': {}}, {'cancel': {'lost': 0}},
                       {'cancel': {'lost': True}}, {'cancel': {'lost': 0.5}}):
            invalid.append(dict(valid, required_test_classes=limits))
        for policy in invalid:
            data['check_policy']['native'] = policy
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                report(data, adopted=ADOPTED)

    def test_case_timings_must_measure_both_phases_and_cannot_replace_case_counts(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        data['check_policy']['native'] = {'kind': 'generated'}
        item = evidence('passed', 'properties')
        run = dict(results(), properties={'native': item})
        valid = {'cases': 2, 'rejected': 0, 'setup_ns': 0, 'judge_ns': 123}
        for invalid in ({'cases': 2, 'setup_ns': 1}, {'cases': 2, 'judge_ns': 0},
                        {'setup_ns': 1, 'judge_ns': 2}, dict(valid, judge_ns=-1),
                        dict(valid, setup_ns=True), dict(valid, judge_ns=1.5),
                        dict(valid, rejected=False), dict(valid, cases=0)):
            item['run']['workload'] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                report(data, run, adopted=ADOPTED)
        item['run']['workload'] = valid
        self.assertEqual(report(data, run, adopted=ADOPTED)['properties']['rules']['refund']['status'], 'passed')

    def test_observed_floors_are_opt_in_kind_specific_and_cannot_be_met_by_configured_limits(self):
        data = inventory(dict(RULE, checks=['retry'], properties={'coverage': 'direct', 'checks': ['native']}))
        data['check_policy']['native'] = {'kind': 'generated', 'test_ids': ['Refund.test_retry']}
        data['protection'] = {'rules': ['refund'], 'scenarios': []}
        data['check_policy']['retry']['required_predicates'] = ['Once']
        for check, field, stats in (('retry', 'depth', {'states': 30, 'depth_limit': 10, 'checked_predicates': ['Once']}),
                                    ('native', 'max_sequence', {'cases': 30, 'sequence_limit': 10})):
            other = 'native' if check == 'retry' else 'retry'
            with self.assertRaisesRegex(ValueError, field):
                report(dict(data, minimums={other: {field: 3}}), adopted=ADOPTED)
            data['minimums'] = {check: {field: 3}}
            item = evidence('passed', 'formal' if check == 'retry' else 'properties')
            if check == 'native':
                item['test_ids'] = ['Refund.test_retry']
            run = results(retry=item) if check == 'retry' else dict(results(), properties={check: item})
            for value in (None, 2, 11):
                item['run']['workload'] = stats if value is None else dict(stats, **{field: value})
                with self.subTest(check=check, value=value), self.assertRaisesRegex(ValueError, field):
                    report(data, run, adopted=ADOPTED)
            item['run']['workload'] = dict(stats, **{field: 3})
            output = report(data, run, adopted=ADOPTED)
            axis = output if check == 'retry' else output['properties']
            self.assertEqual(axis['rules']['refund']['status'], 'passed')
            item['status'] = 'failed'
            item['run']['workload'] = stats
            output = report(data, run, adopted=ADOPTED)
            axis = output if check == 'retry' else output['properties']
            self.assertEqual(axis['rules']['refund']['status'], 'failed')

    def test_invalid_minimums_and_empty_or_short_workloads_are_not_passes(self):
        for limits in ({'retry': {}}, {'unmapped': {'cases': 1}}, {'retry': {'max_sequence': 5}},
                       {'retry': {'cases': 0}}, {'retry': {'cases': True}}, {'retry': []}, None):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                report(dict(inventory(RULE), minimums=limits), adopted=ADOPTED)
        data = dict(inventory(RULE), minimums={'retry': {'concurrency': 2, 'depth_limit': 12}})
        for workload in ({'states': 0}, {'cases': 0, 'states': 3}, {'states': 3, 'depth_limit': 12},
                         {'states': 3, 'concurrency': 2, 'depth_limit': 11}):
            target = inventory(RULE) if 0 in workload.values() else data
            item = dict(PASSED, run=dict(PASSED['run'], workload=workload))
            with self.subTest(workload=workload), self.assertRaises(ValueError):
                report(target, results(retry=item), adopted=ADOPTED)
        with self.assertRaisesRegex(ValueError, '필수 통계 누락'):
            report(data, results(retry=PASSED), adopted=ADOPTED)
        output = report(data, results(retry=FAILED), adopted=ADOPTED)
        self.assertEqual(output['rules']['refund']['status'], 'failed')

    def test_same_id_change_and_removal_keep_previous_review_targets(self):
        previous = report(inventory(dict(RULE, boundaries=[EDGE],
                                         properties={'coverage': 'direct', 'checks': ['old-native']})),
                          adopted=ADOPTED)
        rule = dict(RULE, checks=['model'], properties={'coverage': 'direct', 'checks': ['native']})
        specs = {ORDER: {'기대 결과': '두 번 환불'}, SCREEN: {}}
        output = report(inventory(rule), adopted=specs, previous_report=previous)
        self.assertEqual(output['scenario_changes'][ORDER], {
            'change': 'changed', 'rules': ['refund', 'refund/timeout'],
            'design': ['model', 'race', 'retry'], 'properties': ['native', 'old-native']})
        self.assertEqual(output['scenario_changes'][SCREEN]['change'], 'added')
        removed = report(inventory(), adopted={}, previous_report=previous)
        self.assertEqual(removed['scenario_changes'][ORDER]['change'], 'removed')
        self.assertEqual(removed['scenario_changes'][ORDER]['properties'], ['old-native'])
        self.assertIsNone(removed['scenario_summary']['reviewed_percent'])

    def test_cli_only_counts_adopted_rows_and_rejects_deleted_or_pending_links(self):
        spec = """| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |
| 미채택 변경 | SCN-4 |
| 기존 채택 근거 | 결정 1 |

| 시나리오 ID | 요구사항 ID | 조건과 입력 | 기대 결과 |
| --- | --- | --- | --- |
| SCN-1 | FR-1 | 동시 요청 | 환불 한 번 |
| SCN-2 | FR-1 | 응답 유실 | 재시도 |
| SCN-3 | FR-2 | 주문 취소 | 안내 문구 |
| SCN-4 | 미작성 | 미정 | 미정 |
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
            folder = root / 'docs/specs'
            (folder / 'mobile').mkdir(parents=True)
            path = folder / 'orders.md'
            path.write_text(spec, encoding='utf-8')
            ordinary = spec.replace('| 미채택 변경 | SCN-4 |\n| 기존 채택 근거 | 결정 1 |\n', '')
            for status in ('Draft', 'Retired'):
                (folder / f'{status}.md').write_text(ordinary.replace('Accepted', status), encoding='utf-8')
            mobile = folder / 'mobile/orders.md'
            mobile.write_text(ordinary.split('| SCN-2')[0], encoding='utf-8')
            template = SCRIPT.parent.parent / 'docs/templates/formal-coverage.template.json'
            data = json.loads(template.read_bytes())
            source = root / 'formal-coverage.json'
            source.write_text(json.dumps(data), encoding='utf-8')
            output = root / '.work/reports/formal-coverage/summary.json'

            def cli(expected, *args):
                proc = subprocess.run([sys.executable, SCRIPT, *args], cwd=root, capture_output=True)
                self.assertEqual(proc.returncode, expected, proc.stderr)

            cli(1, '--require-reviewed')
            summary = json.loads(output.read_bytes())
            self.assertEqual(set(summary['scenarios']), {ORDER, RETRY, 'orders.md:SCN-3', SCREEN})
            self.assertEqual(summary['scenarios'][SCREEN]['review'], 'unreviewed')
            self.assertEqual(summary['scenarios'][ORDER]['test_status'], 'not_reported')
            data['rules'][0]['scenarios'].append(SCREEN)
            source.write_text(json.dumps(data), encoding='utf-8')
            cli(0, '--require-reviewed')
            path.write_text(spec.replace('동시 요청', '연속 요청'), encoding='utf-8')
            cli(1, '--check')
            before = output.with_name('before.json')
            output.rename(before)
            cli(0, '--scenario-baseline', before)
            self.assertEqual(list(json.loads(output.read_bytes())['scenario_changes']), [ORDER])
            mobile.unlink()
            cli(2)
            data['rules'][0]['scenarios'][-1] = 'orders.md:SCN-4'
            source.write_text(json.dumps(data), encoding='utf-8')
            cli(2)

    def test_cli_distinguishes_missing_empty_failed_and_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'formal-coverage.json'
            output = root / '.work/reports/formal-coverage/summary.json'
            run = output.with_name('results.json')

            env = {key: value for key, value in os.environ.items()
                   if not key.startswith('GIT_') and key != 'FORMAL_GUARD_SHA256'}
            ci = ci_checkout(root, env)

            def cli(expected, *args):
                proc = subprocess.run([sys.executable, SCRIPT, *args], cwd=root, env=env, capture_output=True)
                self.assertEqual(proc.returncode, expected, proc.stderr)

            def receipt(**checks):
                return dict(results(**checks), ci=ci, inventory_hash=hashlib.sha256(source.read_bytes()).hexdigest())

            cli(2)
            source.write_text(json.dumps(inventory()), encoding='utf-8')
            run.parent.mkdir(parents=True)
            run.write_text(json.dumps(receipt()), encoding='utf-8')
            cli(1, '--strict', '--results', run)
            self.assertIsNone(json.loads(output.read_text(encoding='utf-8'))['summary']['rules']['direct_percent'])
            source.write_text(json.dumps(inventory(dict(RULE, scenarios=[], basis='contract'))), encoding='utf-8-sig')
            cli(2, '--results', run)
            run.write_text(json.dumps(receipt()), encoding='utf-8')
            cli(0)
            cli(2, '--strict')
            cli(1, '--strict', '--results', run)
            cli(2, '--results', 'missing.json')
            cli(2, '--output', source)
            legacy = {'status': 'passed', 'evidence': 'ci/old'}
            run.write_text(json.dumps(receipt(retry=legacy, race=legacy)), encoding='utf-8')
            cli(2, '--strict', '--results', run)
            expected = output.with_name('expected.json')
            args = ('--results', run, '--expected-runs', expected)
            log = output.with_name('run.log')
            log.write_bytes(b'checked')
            identity = dict(id='ci-1', input_hash=hashlib.sha256(b'inputs').hexdigest(),
                            log_hash=hashlib.sha256(log.read_bytes()).hexdigest())
            checks = {'retry': identity, 'race': identity}
            passed = dict(PASSED, evidence=log.relative_to(root).as_posix(), run=dict(PASSED['run'], **identity))
            run.write_text(json.dumps(receipt(retry=passed, race=dict(passed, status='failed'))), encoding='utf-8')

            pin = hashlib.sha256(source.read_bytes()).hexdigest()

            def trust(*paths, records=checks):
                hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths]
                expected.write_text(json.dumps(dict(revision='v2', ci=ci, inventory_hash=pin, checks=records,
                                                    result_hashes=hashes)), encoding='utf-8')

            expected.write_text(json.dumps(dict(revision='v2', ci=ci, inventory_hash=pin, checks=checks)), encoding='utf-8')
            cli(2, *args)
            trust(run)
            cli(0, *args)
            cli(1, '--strict', *args)
            run.write_text(json.dumps(receipt(retry=passed, race=passed)), encoding='utf-8')
            cli(2, '--strict', *args)
            trust(run)
            cli(0, '--strict', *args)
            original = run.read_bytes()
            trusted = json.loads(expected.read_bytes())
            self.assertEqual(json.loads(output.read_bytes())['ci'], ci)
            del env['FORMAL_CI_JOB_ID']
            cli(2, *args)
            env['FORMAL_CI_JOB_ID'] = 'pipeline-42.attempt-3'
            cli(2, *args)
            env['FORMAL_CI_JOB_ID'] = ci['job_id']
            for wrong in (dict(ci, commit='0' * 40), dict(ci, job_id='yesterday'), None):
                with self.subTest(ci=wrong):
                    run.write_text(json.dumps(dict(json.loads(original), ci=wrong)), encoding='utf-8')
                    trust(run)
                    cli(2, *args)
                    # Even a matching pair of old artifacts cannot select its own target.
                    expected.write_text(json.dumps(dict(json.loads(expected.read_bytes()), ci=wrong)), encoding='utf-8')
                    cli(2, *args)
            run.write_bytes(original)
            trust(run)
            for target, content in ((expected, trusted), (run, json.loads(original))):
                for mismatch in (None, '0' * 64):
                    altered = content.copy()
                    if mismatch is None:
                        del altered['inventory_hash']
                    else:
                        altered['inventory_hash'] = mismatch
                    target.write_text(json.dumps(altered), encoding='utf-8')
                    if target == run:
                        trust(run)
                    cli(2, '--strict', *args)
            run.write_bytes(original)
            trust(run)
            saved = source.read_bytes()
            source.write_bytes(saved + b' ')
            cli(2, '--strict', *args)
            source.write_bytes(saved)
            for changed in (dict(passed, executed=2, collected=2),
                            dict(passed, run=dict(passed['run'], workload={'states': 30}))):
                run.write_text(json.dumps(receipt(retry=passed, race=changed)), encoding='utf-8')
                cli(2, *args)
            second = output.with_name('race.json')
            run.write_text(json.dumps(receipt(retry=passed)), encoding='utf-8')
            second.write_text(json.dumps(receipt(race=passed)), encoding='utf-8')
            cli(2, *args, '--results', second)
            trust(run, second)
            cli(0, '--strict', *args, '--results', second)
            cli(2, '--results', second, *args)
            second.write_bytes(second.read_bytes() + b'\n')
            cli(2, *args, '--results', second)
            run.write_bytes(original)
            for change in ({'id': 'previous'}, {'input_hash': '1' * 64}, {'log_hash': '2' * 64}):
                trust(run, records=dict(checks, retry=dict(identity, **change)))
                cli(2, '--strict', *args)
            trust(run, records={'race': identity})
            cli(2, *args)
            trust(run)
            log.write_bytes(b'different')
            cli(2, *args)
            log.unlink()
            cli(2, *args)
            cli(0)
            self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['rules']['refund']['status'], 'not_run')
            run.write_text('{"revision":"v2","results":{},"results":{}}', encoding='utf-8')
            cli(2, '--results', run)

    def test_external_completion_requires_scope_even_for_an_authentic_passing_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith('GIT_') and key != 'FORMAL_GUARD_SHA256'}
            ci = ci_checkout(root, env)
            groups = ['properties', 'properties/orders']
            checks = ['balance', 'refund']
            rule = dict(RULE, scenarios=[], basis='contract', coverage='not_applicable', note='implementation only',
                        checks=[], properties={'coverage': 'direct', 'checks': checks})
            source = root / 'formal-coverage.json'
            source.write_bytes(json.dumps(inventory(rule)).encode())
            schema = Path('docs/templates/formal-manifest.v1.schema.json')
            (root / schema).parent.mkdir(parents=True)
            (root / schema).write_bytes((SCRIPT.parents[1] / schema).read_bytes())
            (root / 'test.log').write_bytes(b'passed')
            identity = dict(id='ci-1', input_hash='1' * 64, log_hash=hashlib.sha256(b'passed').hexdigest())
            item = evidence('passed', 'properties')
            item['run'].update(identity, batch_id='whole-1')
            item['evidence'] = 'test.log'
            binding = dict(ci=ci, revision='v2', inventory_hash=hashlib.sha256(source.read_bytes()).hexdigest())

            def batch(selected, ids=checks, mode='all'):
                receipt = dict(binding, results={}, properties=dict.fromkeys(ids, item))
                if mode:
                    receipt['selection'] = {'mode': mode, 'groups': selected}
                return receipt

            def complete(code, *receipts, expected_batch='whole-1', identities=None):
                args = [sys.executable, SCRIPT, '--complete', '--expected-runs', 'expected.json']
                hashes = []
                for index, receipt in enumerate(receipts):
                    name = f'run{index}.json'
                    raw = json.dumps(receipt).encode()
                    (root / name).write_bytes(raw)
                    hashes.append(hashlib.sha256(raw).hexdigest())
                    args.extend(['--results', name])
                expected = dict(binding, checks=identities or dict.fromkeys(checks, identity), result_hashes=hashes)
                if expected_batch is not None:
                    expected['properties_batch'] = expected_batch
                (root / 'expected.json').write_bytes(json.dumps(expected).encode())
                proc = subprocess.run(args, cwd=root, env=env, capture_output=True)
                self.assertEqual(proc.returncode, code, proc.stderr)

            complete(2, batch(groups))  # A trusted CI receipt cannot define the plan for itself.
            for group, check in zip(groups, checks):
                folder = root / 'tests' / group
                folder.mkdir(parents=True)
                manifest = {'schema_version': 1, 'inputs': [], 'commands': {check: ['python', f'{check}.py']}}
                (folder / 'manifest.json').write_bytes(json.dumps(manifest).encode())
            complete(0, batch(groups[::-1]))
            complete(2, batch(groups), expected_batch=None)
            complete(2, batch(groups), expected_batch='whole-2')
            complete(2, batch(groups), expected_batch=' ')
            # Independently trusted worker IDs can differ, but each result must carry the same dispatch ID.
            identities = dict(balance=identity, refund=dict(identity, id='worker-2'))
            for batch_id, code in (('whole-1', 0), ('whole-2', 2), (None, 2), ('', 2)):
                receipt = batch(groups)
                worker = dict(item['run'], id='worker-2')
                if batch_id is None:
                    del worker['batch_id']
                else:
                    worker['batch_id'] = batch_id
                receipt['properties']['refund'] = dict(item, run=worker)
                complete(code, receipt, identities=identities)
            for mode in (None, 'changed', 'subsystem'):
                complete(2, batch(groups, mode=mode))
            for wrong in ([], groups[:1], groups + ['extra'], ['properties', 'properties/typo'], groups * 2):
                complete(2, batch(wrong))
            complete(2, batch(groups[:1], checks[:1]), batch(groups[1:], checks[1:]))
            complete(2, batch(groups, checks[:1]), batch(groups, checks[1:]))
            manifest['commands'] = {'other': ['python', 'other.py']}
            (folder / 'manifest.json').write_bytes(json.dumps(manifest).encode())
            complete(2, batch(groups))

    def test_remote_scenario_results_need_the_recorded_original_and_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'formal-coverage.json'
            source.write_text(json.dumps(inventory()), encoding='utf-8')
            pin = hashlib.sha256(source.read_bytes()).hexdigest()
            run, tests, expected = root / 'results.json', root / 'tests.json', root / 'expected.json'
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith('GIT_') and key != 'FORMAL_GUARD_SHA256'}
            ci = ci_checkout(root, env)
            run.write_text(json.dumps(dict(results(), ci=ci, inventory_hash=pin)), encoding='utf-8')
            suite = {'ci': ci, 'revision': 'v2', 'run_id': 'suite-1', 'tests': {}}
            remote = ('--results', run, '--expected-runs', expected)
            with_tests = (*remote, '--scenario-results', tests)

            def digest(path):
                return hashlib.sha256(path.read_bytes()).hexdigest()

            def trust(**pins):
                record = dict(revision='v2', ci=ci, inventory_hash=pin, checks={}, result_hashes=[digest(run)], **pins)
                expected.write_text(json.dumps(record), encoding='utf-8')

            def cli(code, *args):
                proc = subprocess.run([sys.executable, SCRIPT, *args], cwd=root, env=env, capture_output=True)
                self.assertEqual(proc.returncode, code, proc.stderr)

            tests.write_text(json.dumps(suite), encoding='utf-8')
            pins = {'scenario_hash': digest(tests), 'scenario_run': 'suite-1'}
            trust(**pins)
            cli(0, *with_tests)
            cli(2, *remote)
            for invalid in ({}, {'scenario_hash': pins['scenario_hash']}, {'scenario_run': 'suite-1'},
                            dict(pins, scenario_run='suite-0'), dict(pins, scenario_hash='0' * 64)):
                with self.subTest(pins=invalid):
                    trust(**invalid)
                    cli(2, *with_tests)
            trust()
            cli(0, *remote)

            tests.write_text(json.dumps(dict(suite, ci=dict(ci, job_id='earlier-job'))), encoding='utf-8')
            trust(scenario_hash=digest(tests), scenario_run='suite-1')
            cli(2, *with_tests)
            tests.write_text(json.dumps({'revision': 'v2', 'tests': {}}), encoding='utf-8')
            cli(0, '--scenario-results', tests)
            trust(scenario_hash=digest(tests), scenario_run='suite-1')
            cli(2, *with_tests)
            cli(2, '--scenario-results', tests, '--output', tests)

            # A trusted suite receipt does not replace the logs of the protected ordinary tests.
            spec = root / 'docs/specs/orders.md'
            spec.parent.mkdir(parents=True, exist_ok=True)
            spec.write_text('''| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |

| 시나리오 ID | 요구사항 ID | 기대 결과 |
| --- | --- | --- |
| SCN-1 | FR-1 | 한 번 환불 |
| SCN-2 | FR-1 | 재시도 |
''', encoding='utf-8')
            source.write_text(json.dumps(dict(inventory(), protection={'rules': [], 'scenarios': [ORDER]})))
            pin = digest(source)
            run.write_text(json.dumps(dict(results(), ci=ci, inventory_hash=pin)))
            log = root / 'suite.log'
            log.write_bytes(b'refund: passed\nretry: passed\n')
            case = dict(status='passed', scenarios=[RETRY, ORDER], evidence='suite.log', log_hash=digest(log))

            def submit(code, first, second=case):
                suite['tests'] = {'refund': first, 'retry': second,
                                  'other': dict(status='passed', scenarios=[RETRY], evidence='remote job 1')}
                tests.write_text(json.dumps(suite))
                trust(scenario_hash=digest(tests), scenario_run='suite-1')
                cli(code, *with_tests)

            submit(0, case)
            local = {'revision': 'v2', 'tests': suite['tests']}
            tests.write_text(json.dumps(local))
            cli(2, '--scenario-results', tests)
            submit(2, {key: value for key, value in case.items() if key != 'log_hash'})
            submit(2, case, dict(case, log_hash='a' * 64))
            submit(2, dict(case, evidence=str(log)))
            submit(2, dict(case, evidence='missing.log'))
            submit(2, dict(case, status='not_run'))
            submit(0, dict(status='not_run', scenarios=[ORDER], evidence='filtered'))
            cli(2, *with_tests, '--output', log)
            log.write_bytes(b'changed after the run')
            cli(2, *with_tests)
            log.write_bytes(b'')
            submit(2, dict(case, log_hash=digest(log)), dict(case, log_hash=digest(log)))


if __name__ == '__main__':
    unittest.main()
