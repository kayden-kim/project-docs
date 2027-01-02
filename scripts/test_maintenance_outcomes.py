# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Check which non-passing tests a maintenance run may tolerate, and what its comparison report claims."""

from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from comparison import baseline_issues, check_outcomes, evaluate, problem, repair_outcome, validate_coverage
from presentation import render


LIMIT = 'unit::Cart.limit'
WINDOWS = 'unit::Cart.windows_only'
KNOWN = 'unit::Cart.known_gap'
EXCEPTIONS = {WINDOWS: dict(status='skipped', reason='runs on Windows CI only'),
              KNOWN: dict(status='expected_failure', reason='ISSUE-7 accepted until the next release')}
PLAN = dict(suites={'unit': dict(layer='unit')}, required={}, protected=[], exceptions=EXCEPTIONS,
            coverage={'floor': dict(scenario='cart:01', layer='unit', observe='charge is never negative',
                                    tests=[LIMIT])})
CASES = {'Cart.limit': 'passed', 'Cart.windows_only': 'skipped', 'Cart.known_gap': 'expected_failure'}


def suite_run(cases=CASES, **changes):
    return dict(suite='unit', side='before', elapsed_ms=100, cases=cases, workload={}, interruption=None,
                code=0, warmup=False, reused=False) | changes


def without(case):
    return {name: status for name, status in CASES.items() if name != case}


class ExceptionPlanTest(unittest.TestCase):
    def test_only_an_explained_optional_test_can_be_excused(self):
        validate_coverage(PLAN)
        validate_coverage({key: value for key, value in PLAN.items() if key != 'exceptions'})
        skipped = EXCEPTIONS[WINDOWS]
        for exceptions in [[], {WINDOWS: 'skipped'}, {WINDOWS: dict(status='skipped')},
                           {WINDOWS: skipped | dict(reason=' ')}, {WINDOWS: skipped | dict(reason=None)},
                           {WINDOWS: skipped | dict(until='2027-02')}, {'Cart.windows_only': skipped},
                           {'absent::Cart.windows_only': skipped},
                           *({WINDOWS: skipped | dict(status=status)}
                             for status in ('failed', 'flaky', 'passed', ['skipped']))]:
            with self.subTest(exceptions=exceptions), self.assertRaises(ValueError):
                validate_coverage(PLAN | dict(exceptions=exceptions))

    def test_mandatory_evidence_cannot_be_excused(self):
        step = dict(kind='tests', command=['run'], format='junit', tests=['Cart.windows_only'])
        condition = PLAN['coverage']['floor'] | dict(tests=[LIMIT, WINDOWS], regressions=[WINDOWS])
        for change in [dict(coverage={'floor': condition}), dict(protected=[WINDOWS]),
                       dict(minimums={WINDOWS: {'cases': 1}}), dict(required={'api': step}),
                       dict(required={'release': dict(kind='group', steps={'api': step})})]:
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'windows_only'):
                validate_coverage(PLAN | change)


class OutcomeTest(unittest.TestCase):
    def test_a_full_run_needs_every_exception_unchanged(self):
        self.assertIsNone(check_outcomes(PLAN, suite_run()))
        self.assertIsNone(problem(PLAN, [suite_run()]))
        for cases in [without('Cart.windows_only'), CASES | {'Cart.windows_only': 'passed'},
                      CASES | {'Cart.windows_only': 'expected_failure'}, CASES | {'Cart.known_gap': 'failed'},
                      CASES | {'Cart.new': 'skipped'}, CASES | {'Cart.limit': 'skipped'},
                      CASES | {'Cart.new': 'expected_failure'}, CASES | {'Cart.new': 'flaky'}]:
            with self.subTest(cases=cases):
                self.assertIsNotNone(check_outcomes(PLAN, suite_run(cases)))
                self.assertIsNotNone(problem(PLAN, [suite_run(cases)]))

    def test_exceptions_alone_are_not_a_successful_run(self):
        for cases in [{}, without('Cart.limit')]:
            for options in [{}, dict(partial=True), dict(repair=True)]:
                with self.subTest(cases=cases, options=options):
                    self.assertIsNotNone(check_outcomes(PLAN, suite_run(cases), **options))

    def test_an_isolated_probe_may_omit_but_not_change_an_exception(self):
        self.assertIsNone(check_outcomes(PLAN, suite_run({'Cart.limit': 'passed'}), partial=True))
        for extra in [{'Cart.windows_only': 'passed'}, {'Cart.new': 'skipped'}, {'Cart.limit': 'failed'}]:
            with self.subTest(extra=extra):
                self.assertIsNotNone(check_outcomes(PLAN, suite_run({'Cart.limit': 'passed'} | extra), partial=True))

    def test_a_repair_baseline_allows_failures_but_no_new_exclusion(self):
        failed = CASES | {'Cart.limit': 'failed'}
        self.assertIsNone(check_outcomes(PLAN, suite_run(failed, code=1), repair=True))
        self.assertIsNotNone(check_outcomes(PLAN, suite_run(failed, code=1)))
        for run in [suite_run(failed, code=2), suite_run(failed, code=None), suite_run(failed, reused=True),
                    suite_run(failed, code=1, interruption='timeout'), suite_run(failed, code=1, error='no report'),
                    suite_run(failed | {'Cart.new': 'skipped'}, code=1),
                    suite_run(failed | {'Cart.known_gap': 'failed'}, code=1)]:
            with self.subTest(run=run):
                self.assertIsNotNone(check_outcomes(PLAN, run, repair=True))

    def test_a_go_parent_can_only_inherit_the_known_subtest_failure(self):
        case = 'shop/cart::TestPay/again'
        parent = 'shop/cart::TestPay'
        known = {'go::' + case: 'amount mismatch'}
        plan = dict(known_failures=known)
        run = suite_run({case: 'failed', parent: 'failed'}, suite='go', format='go', code=1,
                        violations={case: 'amount mismatch'})
        self.assertIsNone(repair_outcome(plan, run, known))
        run['violations'][parent] = 'another defect'
        self.assertIn(parent, repair_outcome(plan, run, known))

    def test_exceptions_apply_only_to_the_suites_that_ran(self):
        plan = PLAN | dict(exceptions=EXCEPTIONS | {'browser::pay': dict(status='skipped', reason='no sandbox')})
        self.assertIsNone(problem(plan, [suite_run()]))
        full = plan | dict(suites=plan['suites'] | {'browser': dict(layer='e2e')})
        browser = suite_run({'login': 'passed', 'pay': 'skipped'}, suite='browser')
        self.assertIsNone(problem(full, [suite_run(), browser]))
        self.assertIsNotNone(problem(full, [suite_run()]))
        self.assertIn('pay', problem(full, [suite_run(), browser | dict(cases={'login': 'passed'})]))


class ComparisonTest(unittest.TestCase):
    def compare(self, goal, before, after, plan=PLAN, **change):
        rounds = 3 if goal == 'speed' else 1
        runs = [[suite_run(before, code=int('failed' in before.values()))],
                [suite_run(after, side='after', elapsed_ms=40)]]
        return evaluate(plan, dict(goal=goal, rounds=rounds) | change, runs * rounds)

    def test_unchanged_exclusions_are_reported_apart_from_passes(self):
        result = self.compare('speed', CASES, CASES)
        self.assertEqual((result['issues'], result['timing']), ([], '단축'))
        self.assertEqual(result['exceptions'], EXCEPTIONS)
        result = self.compare('speed', CASES, CASES | {'Cart.windows_only': 'passed'})
        self.assertIn('windows_only', str(result['issues']))
        self.assertEqual(list(result['exceptions']), [KNOWN])

    def test_repair_keeps_the_exclusions_on_both_sides(self):
        failed = CASES | {'Cart.limit': 'failed'}
        self.assertEqual(self.compare('repair', failed, CASES)['issues'], [])
        for before, after in [(failed | {'Cart.new': 'skipped'}, CASES | {'Cart.new': 'passed'}),
                              (failed, without('Cart.known_gap')),
                              ({'Cart.limit': 'failed'}, CASES)]:
            with self.subTest(before=before, after=after):
                self.assertTrue(self.compare('repair', before, after)['issues'])

    def test_an_excluded_test_cannot_replace_or_cover_anything(self):
        before = CASES | {'Cart.copy': 'passed'}
        coverage = {'floor': PLAN['coverage']['floor'] | dict(tests=[LIMIT, 'unit::Cart.copy'])}
        result = self.compare('simplify', before, CASES, PLAN | dict(coverage=coverage),
                              reductions={'unit::Cart.copy': dict(to=WINDOWS, reason='same input')})
        self.assertIn('대체 검사 통과 근거 없음', str(result['issues']))
        result = self.compare('coverage', CASES, CASES, add={'floor': [WINDOWS]})
        self.assertIn('관찰할 검사 누락', str(result['issues']))

    def test_a_skipped_property_has_no_volume_to_compare(self):
        plan = dict(suites={'check': dict(layer='property')}, coverage={'refund': dict(
            scenario='refund:01', layer='property', observe='one refund', tests=['check::orders/refund'])})
        cases = {'orders/refund': 'passed', 'orders/slow': 'skipped'}
        pair = [[suite_run(cases, suite='check', side=side, elapsed_ms=ms, workload={'orders/refund': {'cases': 9}})]
                for side, ms in [('before', 100), ('after', 40)]]
        change = dict(goal='speed', rounds=3)
        excused = plan | dict(exceptions={'check::orders/slow': dict(status='skipped', reason='needs the device')})
        self.assertEqual(evaluate(excused, change, pair * 3)['issues'], [])
        self.assertTrue(evaluate(plan, change, pair * 3)['issues'])

    def test_baseline_reports_each_kind_of_drift_once(self):
        work = {'cases': 1000, 'rejected': 4, 'class_hits': {'retry': 30}, 'test_ids': ['t.refund']}
        old = suite_run({'a': 'passed', 'b': 'passed'}, workload={'a': work})
        self.assertEqual(baseline_issues(old, suite_run({'b': 'passed', 'a': 'passed'}, elapsed_ms=900,
                                                        workload={'a': dict(work)})), [])
        for cases, measured, expected in [
                ({'a': 'passed'}, work, 'unit::b'),
                ({'a': 'passed', 'b': 'passed', 'c': 'passed'}, work, 'unit::c'),
                ({'a': 'passed', 'b': 'skipped'}, work, 'passed → skipped'),
                (old['cases'], work | dict(cases=500), 'cases 1000 → 500'),
                (old['cases'], work | dict(cases=2000), 'cases 1000 → 2000'),
                (old['cases'], work | dict(class_hits={}), 'class_hits.retry 30 → 미확인'),
                (old['cases'], work | dict(test_ids=[]), 'test_ids.t.refund'),
                (old['cases'], work | dict(rejected=90), 'rejected'),
                (old['cases'], {}, 'cases 1000 → 미확인')]:
            with self.subTest(expected=expected):
                issues = baseline_issues(old, suite_run(cases, workload={'a': measured}))
                self.assertEqual(len(issues), 1, issues)
                self.assertIn(expected, issues[0])

    def test_report_separates_a_candidate_from_an_applied_change(self):
        coverage = PLAN['coverage'] | {'screen': dict(scenario='cart:02', layer='e2e', observe='total is shown',
                                                      tests=['browser::total'])}
        change = dict(id='go', change='faster setup', files=['checks.py'], goal='speed', suites=['unit'])
        record = dict(change=change, result=self.compare('speed', CASES, CASES), decision='keep', scope='checkout',
                      conditions='fixed cart', reason='reviewed', revision='r', base='b', target='t', coverage=coverage,
                      review={'floor': dict(status='direct', tests=[LIMIT], evidence='10 minus 12 stays zero')})
        candidate, applied = render(record), render(record, final=True)
        self.assertIn('최종 적용 미확인', candidate)
        self.assertNotIn('최종 적용 미확인', applied)
        self.assertIn('최종 적용 확인', applied)
        for decision in ('open', 'defer', 'revert'):
            other = record | dict(decision=decision)
            self.assertEqual(render(other), render(other, final=True))
        self.assertIn('선택한 검증 묶음: unit', candidate)
        self.assertIn('direct · 10 minus 12 stays zero', candidate)
        self.assertIn('runs on Windows CI only', candidate)
        self.assertIn('| 통과 | 1 | 1 |', candidate)
        row = next(line for line in candidate.splitlines() if 'total is shown' in line)
        self.assertIn('미실행', row)


if __name__ == '__main__':
    unittest.main()
