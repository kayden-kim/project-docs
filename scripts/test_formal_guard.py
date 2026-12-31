# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Check that protected coverage cannot shrink unnoticed while unrelated changes stay free."""

from copy import deepcopy
import sys
import unittest

if __name__ == '__main__':
    sys.dont_write_bytecode = True

from formal_coverage import report
from formal_guard import regressions
from test_formal_coverage import evidence


ORDER = 'orders.md:SCN-1'
RETRY = 'orders.md:SCN-2'
ADOPTED = {ORDER: {}, RETRY: {}}
EDGE = {'id': 'timeout', 'description': '응답 유실', 'coverage': 'direct', 'checks': ['retry'],
        'properties': {'coverage': 'not_applicable', 'note': '모델에서만 확인'}}
RULE = {'id': 'refund', 'description': '중복 환불 금지', 'source': 'orders:cancel',
        'scenarios': [ORDER, RETRY], 'coverage': 'direct', 'checks': ['retry', 'race'],
        'properties': {'coverage': 'partial', 'checks': ['native'], 'note': '일부 입력'},
        'boundaries': [EDGE]}
OTHER = {'id': 'log', 'description': '기록', 'source': 'orders:log', 'scenarios': [ORDER],
         'coverage': 'direct', 'checks': ['logged']}
TESTS = {'unit': ('passed', [ORDER]), 'e2e': ('passed', [ORDER])}


def summary(*rules, checks=None, tests=TESTS, protected=('refund',), scenarios=(ORDER,)):
    rules = rules or (RULE, OTHER)
    states = dict.fromkeys(['retry', 'race', 'native', 'logged', 'extra'], 'passed') | (checks or {})
    run = {'revision': 'v1', 'results': {}, 'properties': {}}
    for rule in rules:
        for item in (rule, *rule.get('boundaries', [])):
            for axis, mapped in (('results', item), ('properties', item.get('properties', {}))):
                for check in mapped.get('checks', []):
                    scope = 'formal' if axis == 'results' else 'properties'
                    run[axis][check] = evidence(states[check], scope, 'v1')
    scenario_tests = None if tests is None else {'revision': 'v1', 'tests': {
        name: {'status': status, 'scenarios': tags, 'evidence': 'ci'} for name, (status, tags) in tests.items()}}
    policy = {key: {'kind': 'model'} for key in run['results']}
    policy.update({key: {'kind': 'test'} for key in run['properties']})
    result = report({'revision': 'v1', 'rules': list(rules), 'check_policy': policy},
                    run, adopted=ADOPTED, tests=scenario_tests)
    result['protection'] = {'rules': list(protected), 'scenarios': list(scenarios)}
    return result


class GuardTest(unittest.TestCase):
    def assert_messages(self, messages, *expected):
        self.assertEqual(len(messages), len(expected), messages)
        for message, parts in zip(messages, expected):
            for part in parts:
                self.assertIn(part, message)

    def test_additions_reordering_and_unprotected_losses_are_free(self):
        rule = dict(RULE, scenarios=[RETRY, ORDER], checks=['race', 'extra', 'retry'],
                    boundaries=[EDGE, dict(EDGE, id='new')])
        other = dict(OTHER, coverage='none', note='제거', checks=[], scenarios=[RETRY])
        current = summary(other, rule, tests=TESTS | {'new': ('passed', [ORDER]), 'flaky': ('failed', [RETRY])},
                          checks={'logged': 'failed'})
        self.assertEqual(regressions(summary(), current), [])

    def test_weakened_protected_mapping_is_reported_per_axis_and_boundary(self):
        narrowed = dict(RULE, scenarios=[ORDER], coverage='partial', note='축소', checks=['retry', 'extra'],
                        properties={'coverage': 'none', 'note': '제거'})
        self.assert_messages(
            regressions(summary(), summary(narrowed, OTHER)),
            ('설계 규칙 refund', 'direct → partial'),
            ('설계 규칙 refund', '검사', 'race'),
            ('설계 규칙 refund', '시나리오', RETRY),
            ('구현 규칙 refund', 'partial → none'),
            ('구현 규칙 refund', 'native'),
            ('구현 규칙 refund', 'none'),
            ('설계 경계조건 refund/timeout', '시나리오', RETRY))

    def test_boundary_scope_and_removal(self):
        scoped = dict(RULE, boundaries=[dict(EDGE, scenarios=[ORDER])])
        self.assert_messages(regressions(summary(), summary(scoped, OTHER)),
                             ('refund/timeout', RETRY))
        self.assert_messages(regressions(summary(), summary(dict(RULE, boundaries=[]), OTHER)),
                             ('설계 경계조건 refund/timeout', '삭제'), ('구현 경계조건 refund/timeout', '삭제'))

    def test_dropping_protection_and_rule_together_still_fails(self):
        messages = regressions(summary(), summary(OTHER, protected=(), scenarios=()))
        self.assert_messages(
            messages, ('protection.rules', 'refund'), ('protection.scenarios', ORDER),
            ('설계 규칙 refund', '삭제'), ('구현 규칙 refund', '삭제'),
            ('설계 경계조건 refund/timeout',), ('구현 경계조건 refund/timeout',))
        unprotected = summary()
        del unprotected['protection']
        self.assert_messages(regressions(summary(), unprotected), ('refund',), (ORDER,))

    def test_current_protection_needs_passing_checks_without_requiring_old_success(self):
        old = summary(checks={'retry': 'failed', 'logged': 'failed'}, protected=(), scenarios=(ORDER,),
                      tests={'unit': ('failed', [ORDER])})
        passing = summary(protected=('refund', 'log'), tests={'unit': ('passed', [ORDER])})
        self.assert_messages(regressions(old, passing),
                             ('구현 규칙 log', 'unclassified'))
        failing = summary(checks={'retry': 'not_run'}, tests={'unit': ('passed', [ORDER])})
        self.assert_messages(regressions(old, failing),
                             ('설계 규칙 refund', 'retry=not_run'), ('설계 경계조건 refund/timeout', 'retry=not_run'))
        typo = summary(protected=('refnud',))
        self.assert_messages(regressions(summary(protected=()), typo),
                             ('설계 규칙 refnud',), ('구현 규칙 refnud',))

    def test_protected_check_cannot_silently_switch_kinds_or_drop_required_methods(self):
        old = summary()
        old['check_policy']['native'] = {'kind': 'generated', 'test_ids': ['once', 'retry']}
        current = summary()
        self.assert_messages(regressions(old, current), ('native', 'generated', 'test'), ('native', 'once', 'retry'))
        current['check_policy']['native'] = {'kind': 'generated', 'test_ids': ['retry', 'once', 'lost_reply']}
        self.assertEqual(regressions(old, current), [])

    def test_renaming_or_removing_a_protected_predicate_requires_review(self):
        before = summary()
        before['check_policy']['retry']['required_predicates'] = ['AtMostOnce', 'Refunded']
        after = summary()
        after['check_policy']['retry']['required_predicates'] = ['Refunded', 'Other']
        self.assert_messages(regressions(before, after), ('retry', '필수 명제 삭제', 'AtMostOnce'))
        after['check_policy']['retry']['required_predicates'].append('AtMostOnce')
        self.assertEqual(regressions(before, after), [])

    def test_reduced_hit_requirements_and_removed_names_are_protected(self):
        before = summary()
        before['check_policy']['retry']['required_states'] = {'stored': 1}
        before['check_policy']['native'] = {'kind': 'generated', 'required_classes': {'repeat': 10}}
        after = deepcopy(before)
        after['check_policy']['native']['required_classes']['repeat'] = 11
        self.assertEqual(regressions(before, after), [])
        after['check_policy']['native']['required_classes']['repeat'] = 9
        del after['check_policy']['retry']['required_states']
        self.assert_messages(regressions(before, after), ('native', 'repeat', '10 → 9'), ('retry', 'stored', '삭제'))

    def test_per_test_floors_cannot_shrink_or_move_to_another_test(self):
        before = summary()
        before['check_policy']['native'] = {'kind': 'generated', 'test_ids': ['once', 'retry'],
                                            'required_test_classes': {'once': {'repeat': 3}, 'retry': {'lost': 2}}}
        after = deepcopy(before)
        floors = after['check_policy']['native']['required_test_classes']
        floors['once'] = {'repeat': 4, 'extra': 1}
        self.assertEqual(regressions(before, after), [])
        floors['once'] = {'repeat': 2, 'lost': 2}
        del floors['retry']
        self.assert_messages(regressions(before, after), ('native', 'once.repeat', '3 → 2'),
                             ('native', 'retry.lost', '2 → 삭제'))
        del after['check_policy']['native']['required_test_classes']
        self.assert_messages(regressions(before, after), ('once.repeat', '삭제'), ('retry.lost', '삭제'))

    def test_minimums_protect_bounds_not_the_observed_depth(self):
        old = summary()
        old['minimums'] = {'native': {'cases': 100, 'sequence_limit': 8},
                           'retry': {'depth_limit': 12}, 'logged': {'cases': 10}}
        new = summary()
        new['minimums'] = {'native': {'cases': 100, 'sequence_limit': 10}, 'retry': {'depth_limit': 12}}
        new['results']['retry']['run']['workload'] = {'depth': 2, 'depth_limit': 12}
        self.assertEqual(regressions(old, new), [])
        new['minimums'] = {'native': {'cases': 50}}
        self.assert_messages(regressions(old, new), ('native', 'cases', '100 → 50'),
                             ('native', 'sequence_limit', '삭제'), ('retry', 'depth_limit', '삭제'))
        old['minimums']['native']['cases'] = False
        with self.assertRaisesRegex(ValueError, 'minimums'):
            regressions(old, new)

    def test_unselected_previous_pass_cannot_complete_a_protected_rule(self):
        current = summary()
        current['properties']['results']['native']['run']['origin'] = 'previous'
        self.assert_messages(regressions(summary(), current), ('구현 규칙 refund', 'native=previous'))

    def test_required_scenario_tests(self):
        cases = {
            'deleted': ({'unit': ('passed', [ORDER])}, [('사라졌습니다', 'e2e')]),
            'failed': (TESTS | {'e2e': ('failed', [ORDER])}, [('e2e=failed',)]),
            'not_run': (TESTS | {'e2e': ('not_run', [ORDER])}, [('e2e=not_run',)]),
            'not_reported': (None, [('e2e, unit',), ('not_reported',)]),
        }
        for name, (tests, expected) in cases.items():
            with self.subTest(name):
                self.assert_messages(regressions(summary(), summary(tests=tests)), *expected)
        removed = summary()
        del removed['scenarios'][ORDER]
        self.assert_messages(regressions(summary(), removed), (ORDER, '현재 보고서에 없습니다'), ('e2e, unit',))
        self.assert_messages(regressions(summary(), summary(scenarios=(ORDER, RETRY))), (RETRY, '테스트 없음'))

    def test_malformed_baseline_is_rejected(self):
        unprotected = summary()
        del unprotected['protection']
        broken = deepcopy(summary())
        broken['rules']['refund']['checks'] = 'retry'
        inventory = {'revision': 'v1', 'rules': [RULE], 'protection': {'rules': ['refund'], 'scenarios': []}}
        for previous in (None, inventory, unprotected, broken, summary(protected=(), scenarios=()),
                         summary(protected=('gone',)), summary(protected=('refund/timeout',)),
                         summary(scenarios=('gone.md:SCN-1',))):
            with self.subTest(previous=previous and previous.get('protection')), self.assertRaises(ValueError):
                regressions(previous, summary())


if __name__ == '__main__':
    unittest.main()
