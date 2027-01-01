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

    def test_additional_checks_reordering_and_unprotected_losses_are_free(self):
        rule = dict(RULE, scenarios=[RETRY, ORDER], checks=['race', 'extra', 'retry'])
        other = dict(OTHER, coverage='none', note='제거', checks=[], scenarios=[RETRY])
        current = summary(other, rule, tests=TESTS | {'new': ('passed', [ORDER]), 'flaky': ('failed', [RETRY])},
                          checks={'logged': 'failed'})
        self.assertEqual(regressions(summary(), current), [])

    def test_only_changes_to_protected_sources_suggest_review_without_requiring_approval(self):
        old, new = summary(), summary()
        for report in (old, new):
            report['results']['race']['run']['sources_hash'] = 'a' * 64
            report['results']['retry']['run']['sources_hash'] = 'b' * 64
        new['results']['race']['run']['input_hash'] = 'environment-only'
        new['results']['retry']['run']['sources_hash'] = 'c' * 64
        new['properties']['results']['native']['run']['input_hash'] = 'legacy-receipt'
        new['results']['logged']['run']['input_hash'] = 'unprotected'
        self.assertEqual(regressions(old, new), [])
        self.assertEqual(new['review_changes'], {})
        self.assertEqual(new['review_candidates'], {
            'retry': {'axis': 'design', 'rules': ['refund'], 'basis': 'sources_hash'},
            'native': {'axis': 'properties', 'rules': ['refund'], 'basis': 'input_hash'}})

    def test_review_is_bound_to_the_selected_files_and_cannot_be_disabled_silently(self):
        old, new = summary(), summary()
        for data in (old, new):
            data['check_policy']['race']['review_inputs'] = ['orders/race.tla']
            data['results']['race']['run']['review_hash'] = 'a' * 64
        self.assertEqual(regressions(old, new), [])
        new['results']['race']['run']['review_hash'] = 'b' * 64
        self.assert_messages(regressions(old, new), ('refund', 'missing'))
        change = new['review_changes']['refund']
        self.assertEqual(change['inputs'], ['race'])
        new['rule_reviews'] = {'refund': {'change_hash': change['change_hash'],
                                          'design': {'retry': '재시도 기한', 'race': '경합 순서'},
                                          'properties': {'native': '기한 경계값'}}}
        self.assertEqual(regressions(old, new), [])
        new['results']['race']['run']['review_hash'] = 'c' * 64
        self.assert_messages(regressions(old, new), ('refund', 'stale'))
        del new['check_policy']['race']['review_inputs']
        self.assert_messages(regressions(old, new), ('race', '검토 입력 삭제', 'orders/race.tla'))

    def test_review_is_bound_to_the_rule_boundary_and_both_sets_of_checks(self):
        before = summary()
        rule = dict(RULE, description='주문마다 7일 안에 한 번만 환불')
        current = summary(rule, OTHER)
        self.assert_messages(regressions(before, current), ('refund', 'missing'))
        change = current['review_changes']['refund']
        self.assertEqual(change['rows'], ['refund'])
        review = {'change_hash': change['change_hash'], 'design': {'race': '동시 취소 대조'}, 'properties': {}}
        current['rule_reviews'] = {'refund': review}
        self.assert_messages(regressions(before, current), ('refund', 'incomplete'))
        review['design']['retry'] = '응답 유실 후 재시도 대조'
        self.assert_messages(regressions(before, current), ('refund', 'incomplete'))
        review['properties']['native'] = '환불 기한 경계 입력 대조'
        self.assertEqual(regressions(before, current), [])
        current['boundaries']['refund/timeout']['description'] = '14일 뒤 재시도'
        self.assert_messages(regressions(before, current), ('refund', 'stale'))
        self.assertEqual(current['review_changes']['refund']['rows'], ['refund', 'refund/timeout'])
        del current['rule_reviews']
        current['rules']['refund']['description'] = RULE['description']
        self.assert_messages(regressions(before, current), ('refund', 'missing'))
        self.assertEqual(current['review_changes']['refund']['rows'], ['refund/timeout'])

    def test_review_ignores_metadata_but_not_a_changed_condition_in_a_shared_scenario(self):
        before, current = summary(), summary()
        current['scenarios'][ORDER]['spec'] = {'요구사항 ID': 'FR-2'}
        self.assertEqual(regressions(before, current), [])
        current['scenarios'][ORDER]['spec']['조건과 사용자 행동'] = '취소를 동시에 요청'
        self.assert_messages(regressions(before, current), ('refund', 'missing'))
        self.assertEqual(set(current['review_changes']), {'refund'})
        self.assertEqual(current['review_changes']['refund']['scenarios'], [ORDER])

    def test_overlapping_protection_requires_ordinary_test_notes_once_and_pins_their_links(self):
        rules = [RULE, dict(RULE, id='trace')]
        tests = {'unit': ('passed', [ORDER]), 'e2e': ('passed', [RETRY])}
        old = summary(*rules, tests=tests, protected=('trace', 'refund'), scenarios=(ORDER, RETRY))
        new = deepcopy(old)
        for tag in tests['unit'][1] + tests['e2e'][1]:
            new['scenarios'][tag]['spec'] = {'기대 결과': '승인 금액도 보존'}
        self.assert_messages(regressions(old, new), ('refund', 'missing'), ('trace', 'missing'))
        changes = new['review_changes']
        self.assertEqual(changes['refund']['tests'], ['e2e', 'unit'])
        self.assertNotIn('tests', changes['trace'])
        self.assertEqual(new['scenario_review_changes'], {})
        new['rule_reviews'] = {key: {'change_hash': change['change_hash'],
                                     'design': {'retry': '복구 전이', 'race': '동시 전이'},
                                     'properties': {'native': '승인 금액 확인'}} for key, change in changes.items()}
        self.assert_messages(regressions(old, new), ('refund', 'incomplete'))
        notes = new['rule_reviews']['refund']['tests'] = {'unit': '금액 보존'}
        self.assert_messages(regressions(old, new), ('refund', 'incomplete'))
        notes['e2e'] = '재시도 후 잔액 보존'
        self.assertEqual(regressions(old, new), [])
        # Same union of IDs, different evidence for the changed condition.
        new['scenarios'][RETRY]['tests']['unit'] = 'passed'
        self.assert_messages(regressions(old, new), ('refund', 'stale'))

    def test_review_covers_scenario_content_referenced_only_by_a_boundary_in_saved_reports(self):
        # Compare the links in the saved reports, even if older producers did not repeat them on the parent.
        before = summary(dict(RULE, boundaries=[dict(EDGE, scenarios=[RETRY])]), OTHER)
        before['rules']['refund']['scenarios'] = [ORDER]
        before['scenarios'][RETRY]['spec'] = {'기대 결과': '7일 이내 재시도 허용'}
        current = deepcopy(before)
        current['scenarios'][RETRY]['spec']['기대 결과'] = '14일 이내 재시도 허용'
        self.assert_messages(regressions(before, current), ('refund', 'missing'))
        change = current['review_changes']['refund']
        self.assertEqual((change['rows'], change['scenarios']), ([], [RETRY]))
        current['rule_reviews'] = {'refund': {'change_hash': change['change_hash'],
                                             'design': {'retry': '재시도 기한', 'race': '경합 순서'},
                                             'properties': {'native': '기한 경계값'}}}
        self.assertEqual(regressions(before, current), [])
        current['scenarios'][RETRY]['spec']['기대 결과'] = '30일 이내 재시도 허용'
        self.assert_messages(regressions(before, current), ('refund', 'stale'))

    def test_linking_and_unlinking_a_scenario_require_distinct_reviews(self):
        narrow = summary(dict(RULE, scenarios=[ORDER]), OTHER)
        broad = summary()
        self.assert_messages(regressions(narrow, broad), ('규칙 refund', 'missing'))
        added = broad['review_changes']['refund']
        self.assertEqual(added['scenarios'], [RETRY])
        narrow['rule_reviews'] = {'refund': {'change_hash': added['change_hash'],
                                            'design': {'retry': '복구 전이', 'race': '경합 순서'},
                                            'properties': {'native': '중복 입력의 결과'}}}
        problems = regressions(broad, narrow)
        removed = narrow['review_changes']['refund']
        self.assertEqual(removed['scenarios'], [RETRY])
        self.assertNotEqual(added['change_hash'], removed['change_hash'])
        self.assertEqual(removed['status'], 'stale')
        self.assertTrue(any('시나리오 연결' in problem for problem in problems))

    def test_review_rejects_incomplete_axis_instead_of_hashing_a_partial_rule(self):
        current = summary(dict(RULE, description='기한 내 한 번만 환불'), OTHER)
        del current['properties']['rules']['refund']
        with self.assertRaisesRegex(ValueError, 'refund.properties'):
            regressions(summary(), current)

    def test_review_evidence_requires_a_valid_digest_and_nonempty_notes_for_protected_rules(self):
        data = {'revision': 'v1', 'rules': [RULE], 'protection': {'rules': ['refund'], 'scenarios': []},
                'check_policy': {'retry': {'kind': 'model'}, 'race': {'kind': 'model'}, 'native': {'kind': 'test'}}}
        valid = {'change_hash': 'a' * 64, 'design': {'retry': '복구 전이'}, 'properties': {'native': '발행량'}}
        for reviews in ({'other': valid}, {'refund': dict(valid, change_hash='bad')},
                        {'refund': dict(valid, design={'retry': ' '})}, {'refund': dict(valid, properties=True)},
                        {'refund': dict(valid, tests={'e2e': ' '})}):
            with self.subTest(reviews=reviews), self.assertRaisesRegex(ValueError, 'rule_reviews'):
                report(dict(data, rule_reviews=reviews), adopted=ADOPTED)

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
            ('설계 경계조건 refund/timeout', '시나리오', RETRY),
            ('규칙 refund', '재검토', 'missing'))

    def test_boundary_scope_and_removal(self):
        scoped = dict(RULE, boundaries=[dict(EDGE, scenarios=[ORDER])])
        self.assert_messages(regressions(summary(), summary(scoped, OTHER)),
                             ('refund/timeout', RETRY), ('규칙 refund', '재검토'))
        removed = summary(dict(RULE, boundaries=[]), OTHER)
        self.assert_messages(regressions(summary(), removed),
                             ('설계 경계조건 refund/timeout', '삭제'), ('구현 경계조건 refund/timeout', '삭제'),
                             ('규칙 refund', '재검토'))
        change = removed['review_changes']['refund']
        self.assertEqual(change['rows'], ['refund/timeout'])
        removed['rule_reviews'] = {'refund': {'change_hash': change['change_hash'],
                                             'design': {'race': '경합 대조', 'retry': '재시도 대조'},
                                             'properties': {'native': '주문별 적용 대조'}}}
        self.assert_messages(regressions(summary(), removed),
                             ('설계 경계조건 refund/timeout', '삭제'), ('구현 경계조건 refund/timeout', '삭제'))

    def test_new_boundary_needs_a_review_even_when_the_same_checks_cover_it(self):
        before = summary()
        rule = dict(RULE, boundaries=[EDGE, dict(EDGE, id='restart', description='저장 직후 재시작')])
        current = summary(rule, OTHER)
        self.assert_messages(regressions(before, current), ('규칙 refund', '재검토', 'missing'))
        change = current['review_changes']['refund']
        self.assertEqual(change['rows'], ['refund/restart'])
        current['rule_reviews'] = {'refund': {'change_hash': change['change_hash'],
                                             'design': {'retry': '복구 시 저장 키 대조', 'race': '동시 취소 순서 유지'},
                                             'properties': {'native': '재접속 후 결과 대조'}}}
        self.assertEqual(regressions(before, current), [])
        current['boundaries']['refund/restart']['description'] = '응답 직전 재시작'
        self.assert_messages(regressions(before, current), ('규칙 refund', 'stale'))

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

    def test_mutation_alone_pins_the_allowed_failure_witnesses(self):
        def with_witnesses(*names):
            result = summary(protected=(), scenarios=())
            result['protection']['mutations'] = ['skip']
            result['mutations'] = {'items': {'skip': {
                'axis': 'design', 'target': 'refund', 'check': 'retry', 'expected': 'lost',
                'description': '응답 유실', 'verdict': 'detected'}}}
            result['rules']['refund']['bindings'] = {'retry': list(names)}
            return result

        original = with_witnesses('RefundOnce')
        for names in (('Other',), ('RefundOnce', 'Other')):
            self.assert_messages(regressions(original, with_witnesses(*names)), ('필수 검출 시험·명제 변경',))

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

    def test_protected_reach_floors_cannot_be_lowered_or_replaced_by_larger_limits(self):
        old, new = summary(), summary()
        old['minimums'] = {'retry': {'depth': 5}, 'native': {'max_sequence': 8}}
        new['minimums'] = {'retry': {'depth_limit': 30}, 'native': {'sequence_limit': 90, 'max_sequence': 7}}
        self.assert_messages(regressions(old, new), ('native', 'max_sequence', '8 → 7'), ('retry', 'depth', '삭제'))

    def test_configured_bounds_alone_do_not_protect_observed_depth(self):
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

    def test_same_command_and_same_global_ids_cannot_hide_a_lost_rule_binding(self):
        old, new = summary(), summary()
        for data in (old, new):
            data['check_policy']['native']['test_ids'] = ['cancel', 'retry']
            data['properties']['rules']['refund']['bindings'] = {'native': ['retry']}
        new['properties']['rules']['refund']['bindings']['native'] = ['cancel']
        self.assert_messages(regressions(old, new), ('refund', 'native', 'retry'))

    def test_scenario_only_review_follows_conditions_and_the_actual_test_set(self):
        old, new = summary(protected=()), summary(protected=())
        new['scenarios'][ORDER]['spec'] = {'화면 ID': 'VIEW-1'}
        self.assertEqual(regressions(old, new), [])
        new['scenarios'][ORDER]['spec']['기대 결과'] = '주문당 한 번'
        self.assert_messages(regressions(old, new), (ORDER, 'missing'))
        change = new['scenario_review_changes'][ORDER]
        new['scenario_reviews'] = {ORDER: {'change_hash': change['change_hash'], 'tests': {'unit': '반환값'}}}
        self.assert_messages(regressions(old, new), (ORDER, 'incomplete'))
        new['scenario_reviews'][ORDER]['tests']['e2e'] = '영수증과 발행 건수'
        self.assertEqual(regressions(old, new), [])
        new['scenarios'][ORDER]['tests']['audit'] = 'passed'
        self.assert_messages(regressions(old, new), (ORDER, 'stale'))
        del new['scenarios'][ORDER]['tests']['audit']
        new['scenarios'][ORDER]['spec']['조건과 입력'] = '동시 요청'
        self.assert_messages(regressions(old, new), (ORDER, 'stale'))

    def test_scenario_review_input_needs_protection_and_test_notes(self):
        data = {'revision': 'v1', 'rules': [], 'protection': {'rules': [], 'scenarios': [ORDER]}, 'check_policy': {}}
        valid = {'change_hash': 'a' * 64, 'tests': {'unit': '주문당 한 번'}}
        for bad in ({RETRY: valid}, {ORDER: dict(valid, tests={'unit': ''})}, {ORDER: dict(valid, change_hash='a')}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'scenario_reviews'):
                report(dict(data, scenario_reviews=bad), adopted=ADOPTED)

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
        removed = summary(protected=())
        del removed['scenarios'][ORDER]
        self.assert_messages(regressions(summary(protected=()), removed),
                             (ORDER, '현재 보고서에 없습니다'), ('e2e, unit',))
        # The missing row is linked to a protected rule but is not itself a protected scenario.
        broken = summary(scenarios=())
        del broken['scenarios'][ORDER]
        with self.assertRaisesRegex(ValueError, '연결된 시나리오'):
            regressions(broken, summary())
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
