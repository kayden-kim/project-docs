# /// script
# requires-python = ">=3.11"
# ///
"""Check that maintenance records keep failures, deferrals, and comparable costs visible across runs."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from portfolio import analyze, markdown


def run(day, **changes):
    return dict(id=f'run-{day}', environment='windows', started=f'2027-01-{day:02}T01:00:00Z', elapsed_ms=9000,
                command_ms=4000, candidates=[], coverage=[], observations=[], defects=[], measurements=[]) | changes


def candidate(name, kind='cost', **changes):
    return dict(id=name, kind=kind, fingerprint='v1', status='open', reason=f'{name} reason', frequency=1,
                wall_ms=100, setup_ms=10, critical_ms=50) | changes


def observed(*results, test='checkout'):
    return [dict(test=test, mode=mode, status=status) for mode, status in results]


def defect(**changes):
    return dict(id='D-1', test='checkout', status='open', repro='just test checkout --seed 7') | changes


def measured(before, after, **changes):
    return dict(id='browser', workload='checkout-20', before_ms=before, after_ms=after, accepted=True) | changes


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

    def test_later_success_does_not_hide_an_earlier_failure(self):
        for results, flaky in [
            ([('first', 'failed'), ('retry', 'passed')], True),
            ([('isolated', 'passed'), ('suite', 'failed')], True),
            ([('first', 'flaky')], True),
            ([('retry', 'passed')], True),
            ([('first', 'failed'), ('retry', 'failed')], False),
            ([('first', 'passed'), ('suite', 'passed')], False),
            ([('first', 'passed'), ('suite', 'skipped')], False),
        ]:
            with self.subTest(results=results):
                result = analyze(run(1, observations=observed(*results)), [])
                self.assertEqual(result['flaky'], ['checkout'] if flaky else [])
        first = analyze(run(1, observations=observed(('first', 'failed'), ('retry', 'passed'))), [])
        self.assertEqual(first['tests'][0]['first_failure'], {'position': 1, 'mode': 'first'})
        self.assertIn('첫 실행 실패 → 재시도 통과', markdown(first))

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

    def test_improvement_regression_requires_accepted_results_for_the_same_work(self):
        history = [run(1, measurements=[measured(100, 50)]),
                   run(2, environment='linux', measurements=[measured(20, 10)]),
                   run(3, measurements=[measured(50, 5, accepted=False)])]
        for current, status, difference in [
            (measured(80, 60), 'regressed', 30), (measured(50, 40), 'held', 0),
            (measured(80, 60, workload='checkout-40'), 'new', None),
        ]:
            with self.subTest(current=current):
                trend = analyze(run(4, measurements=[current]), history)['measurements'][-1]
                self.assertEqual((trend['status'], trend['since_previous_ms']), (status, difference))
        rejected = analyze(run(4, measurements=[measured(80, 60, accepted=False)]), history)
        self.assertEqual(rejected['measurements'][0]['status'], 'unchecked')
        self.assertEqual(rejected['rejected_measurements'], ['browser'])

    def test_later_final_suite_rechecks_previous_optimization_only_at_equal_volume(self):
        history = [run(1, measurements=[measured(100, 50)], final_sample=dict(workload='checkout-20', elapsed_ms=55))]
        current = run(2, final_sample=dict(workload='checkout-20', elapsed_ms=90))
        result = analyze(current, history)
        self.assertEqual(result['measurements'][0]['since_previous_ms'], 40)
        self.assertEqual(result['measurements'][0]['status'], 'regressed')
        self.assertEqual([row['elapsed_ms'] for row in result['final_samples']], [55, 90])
        current['final_sample']['workload'] = 'checkout-30'
        self.assertEqual(analyze(current, history)['measurements'][0]['status'], 'unchecked')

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
            dict(candidates=[candidate('db'), candidate('db')]), dict(candidates=[candidate('db', reason=' ')]),
            dict(coverage=[covered('unit', 'direct')]), dict(coverage=[covered('unit', 'missing', 'amount')]),
            dict(coverage=[covered('unit', 'unknown'), covered('unit', 'unknown')]),
            dict(coverage=[covered('unit', 'direct', 3)]), dict(observations=observed(('later', 'passed'))),
            dict(observations=observed(('first', ['passed']))), dict(defects=[defect(status='closed')]),
            dict(measurements=[measured(0, 10)]), dict(measurements=[measured(10, 5, accepted=1)]),
            dict(measurements=[measured(10, 5), measured(10, 4)]),
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                analyze(run(2, **changes), [])
        for history in [None, [run(3)], [run(2)], [run(1), run(1)], [run(1) | dict(defects={})]]:
            with self.subTest(history=history), self.assertRaises(ValueError):
                analyze(run(2), history)


if __name__ == '__main__':
    unittest.main()
