# /// script
# requires-python = ">=3.11"
# ///
"""Check that maintenance records keep failures, deferrals, and comparable costs visible across runs."""

from copy import deepcopy
import json
from pathlib import Path
from statistics import median
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from portfolio import analyze
from portfolio_view import markdown


def run(day, **changes):
    return dict(id=f'run-{day}', environment='windows', started=f'2027-01-{day:02}T01:00:00Z', elapsed_ms=9000,
                command_ms=4000, complete=True, candidates=[], coverage=[], observations=[], defects=[], measurements=[]) | changes


def candidate(name, kind='cost', **changes):
    return dict(id=name, kind=kind, fingerprint='v1', status='open', reason=f'{name} reason', frequency=1,
                wall_ms=100, setup_ms=10, critical_ms=50) | changes


def observed(*results, test='checkout'):
    return [dict(test=test, mode=mode, status=status) for mode, status in results]


def defect(**changes):
    return dict(id='D-1', test='checkout', status='open', repro='just test checkout --seed 7') | changes


def measured(before, after, **changes):
    return dict(id='browser', workload='checkout-20', before_ms=before, after_ms=after, accepted=True) | changes


def sampled(before, after, **changes):
    return measured(round(median(before)), round(median(after)), goal='speed', before_samples=before,
                    after_samples=after) | changes


def repaired(**changes):
    row = defect(status='fixed') | changes
    return dict(replay=dict(fingerprint='f', input_sha='i', rule='limit', regression=row['test'])) | row


def conditions(**tests):
    return {key: dict(tests=names) for key, names in tests.items()}


def watched(tests, protected=(), regressions=()):
    """One condition as continuity.condition_map records it."""
    return dict(tests=list(tests), protected=list(protected), regressions=list(regressions))


def duplicate(test):
    return dict(kind='duplicate', test=test, evidence='same cap and the same total')


def covered(layer, status, *tests):
    return dict(scenario='refund', layer=layer, status=status, tests=list(tests))


class PortfolioTest(unittest.TestCase):
    def test_failures_precede_gaps_and_cost_uses_frequency_without_adding_parts(self):
        result = analyze(run(1, candidates=[
            candidate('rare', wall_ms=9000, critical_ms=900),
            candidate('frequent', frequency=20),
            candidate('parallel', frequency=20, wall_ms=500),
            candidate('gap', 'gap', wall_ms=0, setup_ms=0, critical_ms=0),
            candidate('failure', 'failure', wall_ms=0, setup_ms=0, critical_ms=0),
            candidate('finished', 'failure', status='done'),
        ]), [])
        self.assertEqual([row['id'] for row in result['candidates']],
                         ['failure', 'gap', 'parallel', 'frequent', 'rare'])
        self.assertEqual((result['candidates'][2]['daily_critical_ms'], result['candidates'][2]['daily_wall_ms']),
                         (1000, 10000))

    def test_unknown_costs_are_shown_without_a_cost_rank(self):
        def uncosted(name, kind='cost', status='open'):
            return dict(id=name, kind=kind, fingerprint='v1', status=status, reason='cost not measured')

        result = analyze(run(1, candidates=[
            uncosted('a-cost'), candidate('free', frequency=0), uncosted('failure', 'failure'),
            uncosted('held', status='defer'), uncosted('finished', status='done'),
        ]), [])
        self.assertEqual([row['id'] for row in result['candidates']], ['failure', 'free', 'a-cost'])
        self.assertIsNone(result['candidates'][-1]['daily_wall_ms'])
        self.assertEqual(result['deferred'], ['held'])
        report = markdown(result)
        self.assertIn('| 1 | 실패·반례 | failure | cost not measured | 미확인 | 미확인 | 미확인 | 미확인 |', report)
        self.assertIn('| 순위 없음 | 반복 비용 | a-cost |', report)
        # Measuring the cost later does not reopen the same deferral.
        history = [run(1, candidates=[uncosted('held', status='defer')])]
        measured_later = analyze(run(2, candidates=[candidate('held')]), history)
        self.assertEqual((measured_later['candidates'], measured_later['deferrals'][0]['count']), ([], 2))

    def test_proven_risk_orders_failures_and_gaps_without_crossing_kinds(self):
        current = run(2, conditions=conditions(limit=['unit::limit', 'api::limit'], key=['api::key']), candidates=[
            candidate('slow', frequency=900, tests=['unit::limit', 'api::limit', 'api::key']),
            candidate('unlinked', 'gap', frequency=100),
            candidate('unproven', 'gap', frequency=50, tests=['unit::a', 'unit::b', 'unit::c']),
            candidate('sole', 'gap', tests=['api::key']),
            candidate('proven', 'gap', tests=['unit::limit']),
            candidate('failure', 'failure'),
        ])
        result = analyze(current, [run(1, defects=[repaired(test='unit::limit')])])
        rows = {row['id']: row for row in result['candidates']}
        self.assertEqual(list(rows), ['failure', 'proven', 'sole', 'unproven', 'unlinked', 'slow'])
        self.assertEqual({name: (row['confirmed_defects'], row['unique_conditions']) for name, row in rows.items()}, {
            'failure': (None, None), 'proven': (['D-1'], []), 'sole': ([], ['key']), 'unproven': ([], []),
            'unlinked': (None, None), 'slow': (['D-1'], ['key', 'limit'])})
        self.assertEqual((rows['slow']['daily_ms_per_defect'], rows['slow']['daily_ms_per_condition']), (90000, 45000))
        self.assertIsNone(rows['unproven']['daily_ms_per_defect'])
        report = markdown(result)
        self.assertIn('확인한 결함 1개(D-1), 1개당 하루 실행 90,000 ms', report)
        self.assertIn('- **unlinked**: 연결된 시험 기록이 없어 결함 검출과 고유 조건 미확인 · 하루 실행 10,000 ms', report)

    def test_cost_candidates_compare_repeat_cost_before_evidence(self):
        result = analyze(run(2, conditions={}, candidates=[
            candidate('a-plain', tests=['unit::other']), candidate('proven', tests=['unit::limit']),
            candidate('slower', frequency=2, tests=['unit::other']),
            dict(id='uncosted', kind='cost', fingerprint='v1', status='open', reason='not measured', tests=['unit::limit']),
        ]), [run(1, defects=[repaired(test='unit::limit')])])
        self.assertEqual([row['id'] for row in result['candidates']], ['slower', 'proven', 'a-plain', 'uncosted'])
        self.assertIsNone(result['candidates'][-1]['daily_ms_per_defect'])

    def advise(self, *candidates, history=(), **changes):
        result = analyze(run(9, candidates=list(candidates), **changes), list(history))
        return {row['id']: row['recommendation'] for row in result['candidates']}, result

    def test_a_merge_needs_recorded_absence_of_every_reason_to_keep_the_check(self):
        """Each missing or contrary record alone turns the merge into a comparison or keeps the check."""
        shared = {'cap': watched(['e2e::cap', 'unit::cap'])}
        passed = observed(('suite', 'passed'), test='unit::cap')
        replayed = [run(1, defects=[repaired(test='e2e::cap')])]
        clean = dict(history=[run(1)], conditions=shared, observations=passed)
        for changes, action, missing in [
            ({}, 'merge', ''),
            (dict(history=[]), 'compare', '결함 검출'),
            (dict(history=[run(1, complete=False)]), 'compare', '결함 검출'),
            (dict(conditions=conditions(cap=['e2e::cap', 'unit::cap'])), 'compare', '보호·회귀'),
            (dict(conditions={}), 'compare', '고유 관찰: e2e::cap'),
            (dict(observations=[]), 'compare', '남길 시험'),
            (dict(observations=observed(('suite', 'failed'), test='unit::cap')), 'compare', '남길 시험'),
            (dict(conditions=shared | {'shown': watched(['e2e::cap', 'e2e::other'])}), 'compare', '남길 시험'),
            (dict(conditions=shared | {'shown': watched(['e2e::cap'])}), 'speed', '남길 시험'),
            (dict(conditions={'cap': watched(['e2e::cap', 'unit::cap'], protected=['e2e::cap'])}), 'speed', ''),
            (dict(history=replayed), 'speed', ''),
        ]:
            with self.subTest(changes=changes):
                advice, _ = self.advise(candidate('cap', tests=['e2e::cap'], signals=[duplicate('unit::cap')]),
                                        **clean | changes)
                self.assertEqual(advice['cap']['action'], action)
                if missing:
                    self.assertIn(missing, ' '.join(advice['cap']['missing']))
                else:
                    self.assertEqual(advice['cap']['missing'], [])

    def test_a_check_that_may_not_detect_is_repaired_before_any_saving(self):
        weak = dict(kind='weak_oracle', evidence='expected value comes from the product')
        uncosted = dict(id='blind', kind='cost', fingerprint='v1', status='open', reason='slow', tests=['unit::a'],
                        signals=[weak])
        advice, result = self.advise(
            candidate('slow', frequency=900), uncosted, candidate('gap', 'gap'),
            candidate('misses', tests=['unit::b'], signals=[dict(kind='low_detection', evidence='1 of 3 faults')]))
        self.assertEqual([row['id'] for row in result['candidates']], ['gap', 'misses', 'blind', 'slow'])
        self.assertEqual([advice[name]['action'] for name in ('gap', 'misses', 'blind')], ['cover', 'oracle', 'oracle'])
        report = markdown(result)
        self.assertIn('| 3 | 반복 비용 | blind |', report)
        self.assertIn('권장: 판정부터 보강 · 부실한 판정 근거: expected value comes from the product', report)

    def test_parallel_work_unmeasured_cost_and_measured_zero_lead_to_different_steps(self):
        advice, result = self.advise(
            candidate('blocking', setup_ms=40), candidate('parallel', frequency=50, critical_ms=0),
            candidate('never', frequency=0), dict(id='unmeasured', kind='cost', fingerprint='v1', status='open', reason='?'))
        self.assertEqual({name: row['action'] for name, row in advice.items()},
                         {'blocking': 'speed', 'parallel': 'parallel', 'never': 'none', 'unmeasured': 'measure'})
        # A whole day of parallel work delays nobody, so the smaller blocking cost comes first.
        self.assertEqual([row['id'] for row in result['candidates']], ['blocking', 'parallel', 'never', 'unmeasured'])
        self.assertIn('준비 40 ms', advice['blocking']['reason'])
        self.assertIn('완료 시간은 줄지 않음', advice['parallel']['reason'])
        self.assertEqual(advice['unmeasured']['missing'], ['연결된 시험', '실행 비용과 빈도'])

    def test_one_case_run_by_two_steps_is_a_repeated_path_not_a_proven_duplicate(self):
        seen = observed(('suite', 'passed'), test='unit::Cart.cap') + observed(('suite', 'passed'), test='release::Cart.cap')
        advice, result = self.advise(candidate('cap', tests=['unit::Cart.cap']), observations=seen, history=[run(1)],
                                     conditions={'cap': watched(['unit::Cart.cap', 'api::Cart.total'])})
        self.assertEqual(advice['cap']['action'], 'compare')
        self.assertIn('unit::Cart.cap = release::Cart.cap', advice['cap']['reason'])
        advice, result = self.advise(candidate('cap', tests=['unit::Cart.cap']))
        self.assertIsNone(result['candidates'][0]['repeated_tests'])
        self.assertEqual(advice['cap']['action'], 'speed')

    def test_a_defect_missed_in_operation_points_at_the_checks_that_shared_its_condition(self):
        history = [run(1, defects=[repaired(test='api::limit')])]
        linked = dict(history=history, conditions={'limit': watched(['api::limit', 'api::range'])})
        rows = candidate('range', tests=['api::range']), candidate('limit', tests=['api::limit'])
        for outcome, missed in [('missed', ['D-1']), ('detected', None)]:
            with self.subTest(outcome=outcome):
                _, result = self.advise(*rows, **linked, operations=dict(
                    incidents=[dict(id='D-1', outcome=outcome, evidence='incident 7')]))
                found = {row['id']: row['missed_defects'] for row in result['candidates']}
                # The regression test of the defect itself already closed that hole.
                self.assertEqual(found, {'range': missed, 'limit': None})

    def test_only_defects_reproduced_in_completed_earlier_runs_count_once(self):
        history = [
            run(1, defects=[repaired(), defect(id='no-replay', status='fixed'), defect(id='open')]),
            run(2, complete=False, defects=[repaired(id='interrupted'), repaired(id='trial', status='verified_in_trial')]),
            run(3, environment='linux', defects=[repaired(), repaired(
                id='moved', test='e2e', replay=dict(fingerprint='g', input_sha='j', rule='limit', regression='checkout'))]),
        ]
        current = run(4, defects=[repaired(id='today')], candidates=[candidate('db', tests=['checkout'])])
        row, = analyze(current, history)['candidates']
        self.assertEqual((row['confirmed_defects'], row['unique_conditions']), (['D-1', 'moved'], None))
        # An interrupted run proves neither a detection nor its absence.
        row, = analyze(current, history[1:2])['candidates']
        self.assertIsNone(row['confirmed_defects'])

    def test_unchanged_deferral_survives_reopening_attempts_until_conditions_change(self):
        history = [run(1, candidates=[candidate('db', status='defer', reason='shared server')]),
                   run(2, candidates=[candidate('db')]), run(3)]
        unchanged = analyze(run(4, candidates=[candidate('db')]), history)
        self.assertEqual((unchanged['candidates'], unchanged['deferred']), ([], ['db']))
        row = unchanged['deferrals'][0]
        self.assertEqual((row['count'], row['since'], row['reason']), (3, 'run-1', 'shared server'))

        changed = analyze(run(4, candidates=[candidate('db', fingerprint='v2')]), history)
        self.assertEqual(changed['deferred'], [])
        self.assertTrue(changed['candidates'][0]['reopened'])
        self.assertIn('보류 뒤 조건 변경', markdown(changed))

        still_deferred = analyze(run(4, candidates=[candidate('db', fingerprint='v2', status='defer')]), history)
        self.assertEqual((still_deferred['deferred'], still_deferred['deferrals'][0]['count']), (['db'], 1))
        self.assertTrue(still_deferred['deferrals'][0]['changed'])

        finished = run(4, candidates=[candidate('db', status='done')])
        recurred = analyze(run(5, candidates=[candidate('db')]), [*history, finished])
        self.assertEqual([row['id'] for row in recurred['candidates']], ['db'])

    def test_deferrals_remain_outstanding_without_resubmission(self):
        history = [run(1, candidates=[candidate('db', status='defer', reason='shared server', fingerprint='db-v1'),
                                      candidate('cache', status='defer')]),
                   run(2, candidates=[candidate('cache', status='done')])]
        result = analyze(run(3, candidates=[candidate('browser', status='defer')]), history)
        self.assertEqual({row['id']: (row['fingerprint'], row['count'], row['carried']) for row in result['deferrals']},
                         {'db': ('db-v1', 1, True), 'browser': ('v1', 1, False)})
        self.assertEqual(result['deferred'], ['db', 'browser'])
        self.assertIn('| db | 반복 비용 | shared server | db-v1 | 1 | run-1 | 이전 보류 유지 |', markdown(result))

    def test_coverage_keeps_layers_separate_and_reports_lost_checks(self):
        history = [run(1, coverage=[covered('unit', 'direct', 'amount', 'limit'), covered('e2e', 'direct', 'recovery')]),
                   run(2)]
        result = analyze(run(3, coverage=[covered('unit', 'direct', 'amount'), covered('e2e', 'missing'),
                                          covered('formal', 'unknown')]), history)
        layers = result['coverage'][0]['layers']
        self.assertEqual({name: row['status'] for name, row in layers.items()},
                         {'unit': 'direct', 'e2e': 'missing', 'formal': 'unknown'})
        changes = {row['layer']: (row['before'], row['after'], row['removed_tests'])
                   for row in result['coverage_changes']}
        self.assertEqual(changes, {'unit': ('direct', 'direct', ['limit']), 'e2e': ('direct', 'missing', ['recovery']),
                                   'formal': (None, 'unknown', [])})
        self.assertNotIn('%', markdown(result))
        absent = analyze(run(3), history)
        self.assertEqual(absent['coverage_changes'], [])
        self.assertIn('누락이 없다는 뜻은 아니다', markdown(absent))

    def test_interrupted_coverage_never_becomes_the_comparison_baseline(self):
        prior = run(1, coverage=[covered('unit', 'direct', 'refund')])
        stopped = run(2, complete=False, coverage=[covered('unit', 'unknown', 'refund')],
                      defects=[defect()], candidates=[candidate('cache', status='defer')])
        report = analyze(run(3, coverage=prior['coverage']), [prior, stopped])
        self.assertFalse(report['coverage_changes'])
        self.assertEqual(report['deferred'], ['cache'])
        self.assertEqual(report['unresolved'], ['D-1'])

    def test_later_success_does_not_hide_an_earlier_failure(self):
        for results, flaky in [
            ([('first', 'failed'), ('retry', 'passed')], True),
            ([('isolated', 'passed'), ('suite', 'failed')], True),
            ([('first', 'flaky')], True),
            ([('retry', 'passed')], True),
            ([('first', 'failed'), ('retry', 'failed')], False),
            ([('first', 'passed'), ('suite', 'passed')], False),
            ([('first', 'passed'), ('suite', 'skipped')], False),
            ([('first', 'expected_failure'), ('suite', 'passed')], True),
            ([('first', 'expected_failure'), ('suite', 'expected_failure')], False),
        ]:
            with self.subTest(results=results):
                result = analyze(run(1, observations=observed(*results)), [])
                self.assertEqual(result['flaky'], ['checkout'] if flaky else [])
        first = analyze(run(1, observations=observed(('first', 'failed'), ('retry', 'passed'))), [])
        self.assertEqual(first['tests'][0]['first_failure'], {'position': 1, 'mode': 'first'})
        self.assertIn('첫 실행 실패 → 재시도 통과', markdown(first))

    def test_infrastructure_error_is_neither_a_failure_nor_cleared_by_a_pass(self):
        for results, verdict in [
            ([('first', 'error')], 'error'),
            ([('first', 'error'), ('suite', 'passed')], 'error'),
            ([('first', 'passed'), ('suite', 'error')], 'error'),
            ([('first', 'skipped'), ('suite', 'error')], 'error'),
            ([('first', 'expected_failure'), ('suite', 'error')], 'error'),
            ([('first', 'error'), ('suite', 'failed')], 'failed'),
            ([('first', 'failed'), ('retry', 'error'), ('retry', 'passed')], 'flaky'),
        ]:
            with self.subTest(results=results):
                result = analyze(run(1, observations=observed(*results)), [])
                self.assertEqual(result['tests'][0]['verdict'], verdict)
                self.assertEqual(result['errors'], ['checkout'] if verdict == 'error' else [])
                self.assertEqual(result['flaky'], ['checkout'] if verdict == 'flaky' else [])
                self.assertEqual(result['tests'][0]['first_failure'] is None, verdict == 'error')

        broken = run(2, observations=observed(('first', 'error')))
        fixed = analyze(broken, [run(1, defects=[defect(status='fixed')])])
        self.assertEqual((fixed['unresolved'], fixed['defects'][0]['action']), ([], None))
        opened = analyze(broken, [run(1, defects=[defect()])])
        self.assertIn('실행 환경을 복구', opened['defects'][0]['action'])
        unseen = analyze(run(3), [broken])
        self.assertEqual(unseen['tests'][0]['verdict'], 'unobserved')
        self.assertIn('run-2: 실행 오류', markdown(unseen))

    def test_expected_failure_is_reported_and_never_resolves_a_defect(self):
        current = run(2, observations=observed(('first', 'expected_failure'), ('suite', 'skipped')))
        for status in ('open', 'fixed'):
            with self.subTest(status=status):
                result = analyze(current, [run(1, defects=[defect(status=status)])])
                self.assertEqual(result['tests'][0]['verdict'], 'expected_failure')
                self.assertIsNotNone(result['defects'][0]['action'])
                self.assertIn('예상된 실패 (통과 아님)', markdown(result))
        failed = analyze(run(1, observations=observed(('first', 'expected_failure'), ('suite', 'failed'))), [])
        self.assertEqual(failed['tests'][0]['verdict'], 'failed')

    def test_previous_instability_remains_visible_after_a_pass_or_missing_result(self):
        history = [run(1, observations=observed(('first', 'failed'), ('retry', 'passed')))]
        for current in [run(2, observations=observed(('first', 'passed'))), run(2)]:
            with self.subTest(current=current):
                result = analyze(current, history)
                self.assertEqual(result['flaky'], [])
                self.assertEqual(result['tests'][0]['unstable_runs'], ['run-1'])
                self.assertIn('run-1: 불안정', markdown(result))
        other = analyze(run(2, environment='linux', observations=observed(('first', 'passed'))), history)
        self.assertIsNone(other['tests'][0]['previous'])

    def test_defects_stay_open_until_updated_and_recurrence_is_reported(self):
        opened = run(1, defects=[defect()])
        carried = analyze(run(2, environment='linux', observations=observed(('first', 'passed'))), [opened])
        self.assertEqual(carried['unresolved'], ['D-1'])
        self.assertTrue(carried['defects'][0]['carried'])
        self.assertIn('just test checkout --seed 7', markdown(carried))

        failed_then_passed = observed(('first', 'failed'), ('isolated', 'passed'))
        fixed = run(2, defects=[defect(status='fixed')], observations=failed_then_passed)
        resolved = analyze(fixed, [opened])
        self.assertEqual((resolved['unresolved'], resolved['defects'][0]['action']), ([], None))
        self.assertEqual([event['status'] for event in resolved['defects'][0]['events']], ['open', 'fixed'])

        recurred = analyze(run(3, observations=failed_then_passed), [opened, fixed])
        self.assertIn('재발 여부 확인', markdown(recurred))
        reopened = analyze(run(3, defects=[defect()]), [opened, fixed])
        self.assertEqual(reopened['unresolved'], ['D-1'])
        self.assertTrue(reopened['defects'][0]['reopened'])

    def test_trial_verification_and_recurrence_stay_unresolved_across_runs(self):
        history = [run(1, defects=[defect()]), run(2, defects=[defect(status='verified_in_trial')])]
        passed = observed(('first', 'passed'))
        trial = analyze(history[1], history[:1])
        self.assertEqual((trial['unresolved'], trial['defects'][0]['carried']), (['D-1'], False))
        self.assertIn('--check', trial['defects'][0]['action'])

        carried = analyze(run(3, observations=passed), history)
        self.assertEqual((carried['unresolved'], carried['defects'][0]['status']), (['D-1'], 'verified_in_trial'))
        self.assertIn('이전 실행의 사본', carried['defects'][0]['action'])

        history += [run(3, defects=[defect(status='fixed')]), run(4, defects=[defect(status='reopened')])]
        self.assertEqual(analyze(history[2], history[:2])['unresolved'], [])
        recurred = analyze(run(5, observations=passed), history)
        self.assertEqual((recurred['unresolved'], recurred['defects'][0]['reopened']), (['D-1'], True))
        self.assertIn('run-1 미해결 → run-2 미해결: 격리 사본에서만 수정 확인 → run-3 수정 완료 → run-4 미해결: 수정 뒤 재발',
                      markdown(recurred))

    def test_trend_needs_repeated_separated_samples_of_the_same_accepted_work(self):
        history = [run(1, measurements=[sampled([100, 104, 98], [50, 52, 49])]),
                   run(2, environment='linux', measurements=[sampled([20, 21, 22], [10, 11, 12])]),
                   run(3, measurements=[sampled([50, 51, 52], [5, 6, 7], accepted=False)])]
        for current, status, difference in [
            (sampled([80, 82, 79], [60, 61, 59]), 'regressed', 30),
            (sampled([51, 300, 50], [40, 41, 39]), 'held', None),
            (sampled([70, 300, 52], [40, 41, 39]), 'held', None),
            (sampled([41, 40, 42], [30, 31, 32]), 'faster', -9),
            (sampled([80, 82], [60, 61]), 'insufficient', None),
            (measured(80, 60), 'insufficient', None),
            (sampled([80, 82, 79], [60, 61, 59], workload='checkout-40'), 'new', None),
        ]:
            with self.subTest(current=current):
                result = analyze(run(4, measurements=[current]), history)
                trend = result['measurements'][-1]
                self.assertEqual((trend['status'], trend['since_previous_ms']), (status, difference))
                self.assertEqual('| 회귀 의심 |' in markdown(result), status == 'regressed')
        rejected = analyze(run(4, measurements=[sampled([80, 82, 79], [60, 61, 59], accepted=False)]), history)
        self.assertEqual(rejected['measurements'][0]['status'], 'unchecked')
        self.assertEqual(rejected['rejected_measurements'], ['browser'])

    def test_final_suite_time_never_judges_an_individual_improvement(self):
        history = [run(1, measurements=[sampled([100, 104, 98], [50, 52, 49])],
                       final_sample=dict(workload='checkout-20', elapsed_ms=55))]
        current = run(2, final_sample=dict(workload='checkout-20', elapsed_ms=900))
        result = analyze(current, history)
        self.assertEqual((result['measurements'][0]['status'], result['measurements'][0]['since_previous_ms']),
                         ('unchecked', None))
        self.assertEqual([row['elapsed_ms'] for row in result['final_samples']], [55, 900])
        current['final_sample']['workload'] = 'checkout-30'
        self.assertEqual([row['elapsed_ms'] for row in analyze(current, history)['final_samples']], [900])

    def test_savings_need_a_confirmed_speedup_and_known_frequency(self):
        before, after = [100, 104, 98], [50, 52, 49]
        current = run(1, measurements=[
            sampled(before, after, frequency=20, investment_ms=2500),
            sampled(before, after, id='no-investment', frequency=20),
            sampled(before, after, id='no-frequency', investment_ms=2500),
            sampled(before, after, id='unused', frequency=0, investment_ms=2500),
            sampled(before, [50, 99, 49], id='noisy', frequency=20, investment_ms=2500),
            sampled(before, after, id='simpler', goal='simplify', frequency=20, investment_ms=2500),
            measured(100, 50, id='no-samples', goal='speed', frequency=20, investment_ms=2500),
            sampled(before, after, id='rejected', accepted=False, frequency=20, investment_ms=2500),
        ])
        result = analyze(current, [])
        rows = {row['id']: row for row in result['savings']}
        self.assertEqual({name: (row['daily_saved_ms'], row['payback_days']) for name, row in rows.items()},
                         {'browser': (1000, 2.5), 'no-investment': (1000, None)} | dict.fromkeys(
                             ('no-frequency', 'unused', 'noisy', 'simpler', 'no-samples'), (None, None)))
        self.assertEqual({name for name, row in rows.items() if row['reason']},
                         {'no-frequency', 'unused', 'noisy', 'simpler', 'no-samples'})
        report = markdown(result)
        self.assertIn('| browser | 50 | 20 | 1,000 | 2,500 | 2.5 |', report)
        self.assertIn('| no-investment | 50 | 20 | 1,000 | 미측정 | 계산 불가 |', report)
        self.assertEqual(analyze(run(2), [current])['savings'], [])

    def test_operating_payback_needs_every_cost_and_an_uninterrupted_run(self):
        before, after = [100, 104, 98], [50, 52, 49]
        operating = dict(copy_ms=300, snapshot_ms=100, verify_ms=50, write_ms=20, history_ms=10, parse_ms=20)
        uncopied = {key: value for key, value in operating.items() if key != 'copy_ms'}

        def saving(name, **changes):
            return sampled(before, after, **dict(id=name, frequency=20, investment_ms=2500) | changes)

        result = analyze(run(1, measurements=[
            saving('full', operating_ms=operating), saving('free-copy', operating_ms=operating | dict(copy_ms=0)),
            saving('no-copy', operating_ms=uncopied), saving('no-data'),
            saving('resumed', operating_ms=operating, resumed=True),
            sampled(before, after, id='no-command', frequency=20, operating_ms=operating),
            saving('unused', frequency=0, operating_ms=operating),
        ]), [])
        rows = {row['id']: row for row in result['savings']}
        self.assertEqual({name: (row['operating_status'], row['payback_days'], row['operating_payback_days'])
                          for name, row in rows.items()}, {
            'full': ('measured', 2.5, 3.0), 'free-copy': ('measured', 2.5, 2.7), 'no-copy': ('partial', 2.5, None),
            'no-data': ('missing', 2.5, None), 'resumed': ('resumed', None, None), 'no-command': ('partial', None, None),
            'unused': ('measured', None, None)})
        self.assertEqual((rows['no-copy']['operating_missing'], rows['no-command']['operating_missing']),
                         (['copy_ms'], ['investment_ms']))
        report = markdown(result)
        self.assertIn('| full | 300 | 100 | 50 | 20 | 10 | 20 | 3,000 | 3.0 | 모두 측정 |', report)
        self.assertIn('| no-copy | 미측정 | 100 | 50 | 20 | 10 | 20 | 계산 불가 | 계산 불가 | 일부 미측정: 사본 준비 |', report)
        self.assertIn('| 운영 비용 기록 없음 |', report)
        self.assertIn('| 중단 후 재개하여 계산하지 않음 |', report)

    def test_costs_remain_separate_and_only_compare_the_same_environment(self):
        result = analyze(run(3, elapsed_ms=7000, command_ms=3000), [run(1), run(2, environment='linux')])
        self.assertEqual(result['costs'], [dict(run='run-1', elapsed_ms=9000, command_ms=4000),
                                           dict(run='run-3', elapsed_ms=7000, command_ms=3000)])
        report = markdown(result)
        self.assertIn('| run-3 | 7,000 | 3,000 |', report)
        self.assertNotIn('10,000', report)

    def test_analysis_is_serializable_and_does_not_change_records(self):
        history = [run(1, candidates=[candidate('db', status='defer')], defects=[defect()],
                       measurements=[measured(100, 50)])]
        current = run(2, candidates=[candidate('db'), candidate('a|b', reason='line 1\nline 2')],
                      coverage=[covered('unit', 'direct', 'amount')], defects=[defect(repro='echo ```\njust test')],
                      observations=observed(('first', 'failed')), measurements=[measured(70, 60)])
        original = deepcopy((current, history))
        result = analyze(current, history)
        self.assertEqual(markdown(json.loads(json.dumps(result))), markdown(result))
        self.assertEqual((current, history), original)
        self.assertIn(r'a\|b', markdown(result))
        self.assertIn('  ````text\n  echo ```\n  just test\n  ````', markdown(result))

    def test_malformed_or_ambiguous_records_are_rejected(self):
        for changes in [
            dict(elapsed_ms=True), dict(command_ms=-1), dict(started='2027-01-02T01:00:00'),
            dict(started='2027-01-02T01:00:00+09:00'), dict(started='yesterday'), dict(coverage=None),
            dict(candidates=['db']), dict(candidates=[{'id': 'db'}]), dict(candidates=[candidate('db', kind='slow')]),
            dict(candidates=[candidate('db', setup_ms=101)]), dict(candidates=[candidate('db', critical_ms=101)]),
            dict(candidates=[candidate('db', frequency=None)]),
            dict(candidates=[dict(id='db', kind='cost', fingerprint='v1', status='defer', reason='slow', wall_ms=100)]),
            dict(candidates=[candidate('db'), candidate('db')]), dict(candidates=[candidate('db', reason=' ')]),
            dict(coverage=[covered('unit', 'direct')]), dict(coverage=[covered('unit', 'missing', 'amount')]),
            dict(coverage=[covered('unit', 'unknown'), covered('unit', 'unknown')]),
            dict(coverage=[covered('unit', 'direct', 3)]), dict(observations=observed(('later', 'passed'))),
            dict(observations=observed(('first', ['passed']))), dict(defects=[defect(status='closed')]),
            dict(measurements=[measured(0, 10)]), dict(measurements=[measured(10, 5, accepted=1)]),
            dict(measurements=[measured(10, 5), measured(10, 4)]),
            dict(measurements=[measured(10, 5, before_samples=[])]),
            dict(measurements=[measured(10, 5, before_samples=[10, 11, 12])]),
            dict(measurements=[measured(10, 1, after_samples=[True])]),
            dict(measurements=[measured(10, 5, goal='repair')]), dict(measurements=[measured(10, 5, frequency=None)]),
            dict(measurements=[measured(10, 5, investment_ms=1.5)]),
            dict(measurements=[measured(10, 5, resumed=1)]), dict(measurements=[measured(10, 5, operating_ms=None)]),
            dict(measurements=[measured(10, 5, operating_ms=dict(review_ms=1))]),
            dict(measurements=[measured(10, 5, operating_ms=dict(copy_ms=None))]),
            dict(measurements=[measured(10, 5, operating_ms=dict(copy_ms=-1))]),
            dict(measurements=[measured(10, 5, operating_ms=dict(copy_ms=float('nan')))]),
            dict(candidates=[candidate('db', tests='unit::db')]), dict(candidates=[candidate('db', tests=[1])]),
            dict(conditions=[]), dict(conditions={'limit': ['unit::limit']}), dict(conditions={'limit': {}}),
            *(dict(candidates=[candidate('db', **fields)]) for fields in (
                dict(signals=[duplicate('unit::b')]), dict(tests=['unit::a'], signals=[]),
                dict(tests=['unit::a'], signals=[duplicate('unit::a')]),
                dict(tests=['unit::a'], signals=[dict(kind='duplicate', evidence='same')]),
                dict(tests=['unit::a'], signals=[dict(kind='weak_oracle', evidence=' ')]),
                dict(tests=['unit::a'], signals=[dict(kind='slow', evidence='9 s')]),
                dict(tests=['unit::a'], signals=[dict(kind='weak_oracle', evidence='x', test='unit::b')]))),
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                analyze(run(2, **changes), [])
        for history in [None, [run(3)], [run(2)], [run(1), run(1)], [run(1) | dict(defects={})]]:
            with self.subTest(history=history), self.assertRaises(ValueError):
                analyze(run(2), history)


if __name__ == '__main__':
    unittest.main()
