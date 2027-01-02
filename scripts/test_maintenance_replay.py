# /// script
# requires-python = ">=3.11"
# ///
"""Check that a repair and its defect need the same counterexample to fail before the change and pass after it."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from evidence import collect, digest
from replay import replay_issue, replay_specs, validate_defects, validate_replays, verify_repairs
from runtime import tree


TEST = 'unit::Cart.limit'
RULE = 'rules::cart/floor'
REPRO = 'charge(10, 12) returns -2'
PLAN = dict(suites={'unit': dict(layer='unit', format='junit', command=['run']),
                    'go': dict(layer='unit', format='go', command=['go'], result='stdout'),
                    'rules': dict(layer='property', format='properties', command=['just'], result='.work/p.json')},
            coverage={'floor': dict(tests=[TEST]), 'copy': dict(tests=['unit::Cart.copy']),
                      'generated': dict(tests=[RULE]), 'retry': dict(tests=['go::shop::TestPay/retry'])})
REPLAY = dict(rule='floor', input='case.json', repro=REPRO, violation='negative charge',
              command=[sys.executable, '-B', 'replay.py', '{result}', '--case={input}'])
CHANGE = dict(id='floor', goal='repair', files=['price.py'], replays={TEST: REPLAY})
# Replays the recorded amounts through the price implementation of its own checkout.
RUNNER = '''import json
import sys
from price import charge
total, amount = json.load(open(sys.argv[2].removeprefix('--case=')))
failed = charge(total, amount) < 0
with open(sys.argv[1], 'w') as report:
    report.write('<testsuite tests="1" failures="%d"><testcase classname="Cart" name="limit">%s</testcase></testsuite>'
                 % (failed, '<failure type="AssertionError" message="negative charge"/>' if failed else ''))
sys.exit(failed)
'''


def change(**fields):
    return CHANGE | dict(replays={TEST: REPLAY | fields})


def executed(spec, side, **fields):
    """The receipt that collect() returns for one replay of the default test."""
    return dict(suite='unit', side=side, command=spec['command'], format=spec['format'], interruption=None,
                reused=False, code=int(side == 'before'),
                violations={spec['tests'][0]: 'negative charge'} if side == 'before' else {},
                cases={'Cart.limit': 'failed' if side == 'before' else 'passed'}) | fields


def repaired(item=CHANGE, **fields):
    """An accepted repair with one recorded run per side."""
    row = dict(change=item, decision='keep', base='old', target='new', replays=[],
               result=dict(before={TEST: 'failed'}, after={TEST: 'passed'}, violations={TEST: 'negative charge'}))
    for side, snapshot in (('before', 'old'), ('after', 'new')):
        for test, spec, witness in replay_specs(PLAN, item, {'case.json': 'sha'}):
            row['replays'].append(dict(test=test, side=side, witness=witness, run=executed(spec, side, tree=snapshot)))
    return deepcopy(row | fields)


class ReplayTest(unittest.TestCase):
    def rejects(self, function, *args):
        with self.assertRaises(ValueError) as caught:
            function(*args)
        return str(caught.exception)

    def test_recorded_input_fails_on_the_defect_and_passes_on_the_fix(self):
        validate_replays(PLAN, CHANGE)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            folder = base / 'report'
            (folder / 'raw').mkdir(parents=True)
            state = dict(sequence=0, deadline=time.time() + 60, reserve=0)
            row = repaired(replays=[])
            for side, result in (('before', 'total - amount'), ('after', 'max(0, total - amount)')):
                root = base / side
                subprocess.run(['git', 'init', '-q', root], check=True)
                for name, data in [('price.py', f'def charge(total, amount):\n    return {result}\n'),
                                   ('replay.py', RUNNER), ('case.json', '[10, 12]')]:
                    (root / name).write_text(data, encoding='utf-8')
                files = tree(root)
                row['base' if side == 'before' else 'target'] = digest(files)
                for test, spec, witness in replay_specs(PLAN, CHANGE, files):
                    run = collect(folder, state, root, 'unit', spec, side) | dict(tree=digest(files))
                    self.assertIsNone(replay_issue(test, spec, run, side), run)
                    row['replays'].append(dict(test=test, side=side, witness=witness, run=run))
            verify_repairs(json.loads(json.dumps(row)))
            (root / 'case.json').write_text('[12, 10]', encoding='utf-8')
            self.assertNotEqual(replay_specs(PLAN, CHANGE, tree(root))[0][2]['fingerprint'], witness['fingerprint'])

    def test_only_a_fixed_and_connected_counterexample_is_accepted(self):
        seeded = change(seed=0, path='0:3', regression='unit::Cart.floor',
                        command=['run', '{input}', '--seed={seed}', '{path}'])
        validate_replays(PLAN, seeded)
        _, spec, _ = replay_specs(PLAN, seeded, {'case.json': 'sha'})[0]
        self.assertEqual(spec['command'], ['run', 'case.json', '--seed=0', '0:3'])
        for fields in [dict(rule='copy'), dict(rule='absent'), dict(input='price.py'), dict(repro=' '),
                       dict(command=['run']), dict(seed=7), dict(path='0:3'), dict(command=['run', '{input}', '{seed}']),
                       dict(seed=-1, command=['run', '{input}', '{seed}']),
                       dict(seed=True, command=['run', '{input}', '{seed}']), dict(regression='Cart.limit'),
                       dict(format='go'), dict(case='Cart.other'), dict(passed=True)]:
            with self.subTest(fields=fields):
                self.rejects(validate_replays, PLAN, change(**fields))
        for other in [{k: v for k, v in CHANGE.items() if k != 'replays'}, CHANGE | dict(replays={}),
                      CHANGE | dict(goal='simplify'), CHANGE | dict(replays={'Cart.limit': REPLAY})]:
            self.rejects(validate_replays, PLAN, other)
        self.assertIn('case.json', self.rejects(replay_specs, PLAN, CHANGE, {'price.py': 'sha'}))

    def test_generated_check_can_replay_one_input_under_its_own_report(self):
        item = CHANGE | dict(replays={RULE: REPLAY | dict(rule='generated', format='junit', case='Floor.replay')})
        validate_replays(PLAN, item)
        _, spec, _ = replay_specs(PLAN, item, {'case.json': 'sha'})[0]
        # The fixed receipt path belongs to the full suite, not to this command.
        self.assertNotIn('result', spec)
        run = executed(spec, 'before', suite='rules', cases={'Floor.replay': 'failed'})
        self.assertIsNone(replay_issue(RULE, spec, run, 'before'))
        self.assertTrue(replay_issue(RULE, spec, run | dict(cases={'cart/floor': 'failed'}), 'before'))

    def test_go_parent_is_part_of_its_subtest_but_another_failure_is_not(self):
        test = 'go::shop::TestPay/retry'
        item = CHANGE | dict(replays={test: REPLAY | dict(rule='retry')})
        _, spec, _ = replay_specs(PLAN, item, {'case.json': 'sha'})[0]
        self.assertEqual(spec['result'], 'stdout')
        cases = {'shop::TestPay': 'failed', 'shop::TestPay/retry': 'failed'}
        run = executed(spec, 'before', suite='go', cases=cases)
        self.assertIsNone(replay_issue(test, spec, run, 'before'))
        self.assertTrue(replay_issue(test, spec, run | dict(cases=cases | {'shop::TestCart': 'failed'}), 'before'))

    def test_javascript_name_filter_may_skip_other_tests_but_not_the_target(self):
        target, other = 'cart.test.ts::floor', 'cart.test.ts::copy'
        for kind in ('jest', 'vitest'):
            spec = dict(command=['run'], format=kind, tests=[target], violation='negative charge')
            for side, verdict in [('before', 'failed'), ('after', 'passed'), ('final', 'passed')]:
                for cases, accepted in [({target: verdict, other: 'skipped'}, True), ({target: 'skipped'}, False),
                                        ({target: verdict, other: 'passed'}, False), ({other: 'skipped'}, False)]:
                    with self.subTest(kind=kind, side=side, cases=cases):
                        issue = replay_issue('web::' + target, spec, executed(spec, side, suite='web', cases=cases), side)
                        self.assertEqual(issue is None, accepted, issue)

    def test_anything_but_the_target_verdict_is_not_a_reproduction(self):
        _, spec, _ = replay_specs(PLAN, CHANGE, {'case.json': 'sha'})[0]
        for side in ('before', 'after', 'final'):
            good = executed(spec, side)
            self.assertIsNone(replay_issue(TEST, spec, good, side))
            swapped = 'passed' if side == 'before' else 'failed'
            for fields in [dict(cases={'Cart.limit': swapped}), dict(cases={'Cart.limit': 'skipped'}),
                           dict(cases={'Cart.limit': 'flaky'}), dict(cases={'Cart.limit': 'expected_failure'}),
                           dict(cases={}), dict(cases=good['cases'] | {'Cart.copy': 'skipped'}), dict(reused=True),
                           dict(code=2), dict(code=None, interruption='timeout'), dict(error='no report'),
                           dict(command=['other']), dict(format='go'), dict(suite='go'), dict(side='probe')]:
                with self.subTest(side=side, fields=fields):
                    self.assertTrue(replay_issue(TEST, spec, good | fields, side))

    def test_repair_needs_matching_runs_for_every_failure(self):
        verify_repairs(repaired())
        verify_repairs(dict(change=dict(goal='simplify'), result={}))
        before, after = repaired()['replays']
        changed = replay_specs(PLAN, CHANGE, {'case.json': 'edited'})[0][2]
        for replays in [[], [before], [after], [before, after, after], [before, after | dict(witness=changed)],
                        [before | dict(witness=before['witness'] | dict(input_sha='edited')), after],
                        [before | dict(run=before['run'] | dict(tree='new')), after],
                        [before, after | dict(run=after['run'] | dict(cases={'Cart.limit': 'failed'}))]]:
            with self.subTest(replays=replays):
                self.rejects(verify_repairs, repaired(replays=replays))
        self.assertIn('unit::Cart.copy', self.rejects(verify_repairs, repaired(result=dict(
            before={TEST: 'failed', 'unit::Cart.copy': 'failed'}, after={TEST: 'passed'}))))
        self.rejects(verify_repairs, repaired(change=change(repro='another defect')))

    def test_regression_must_detect_the_defect_and_pass_after_the_fix(self):
        item = change(regression='unit::Cart.floor')
        passed = {'unit::Cart.floor': 'passed'}
        regression = 'unit::Cart.floor'
        failed = {regression: 'failed'}
        for before, after, reason in [(passed, passed, ''), ({}, passed, ''), ({}, {}, ''),
                                      (failed, {}, 'negative charge'), (failed, passed, 'database offline'),
                                      ({regression: 'error'}, passed, 'negative charge')]:
            with self.subTest(before=before, after=after, reason=reason):
                self.rejects(verify_repairs, repaired(item, result=dict(
                    before={TEST: 'failed'} | before, after={TEST: 'passed'} | after,
                    violations={TEST: 'negative charge', regression: reason})))
        verify_repairs(repaired(item, result=dict(before={TEST: 'failed'} | failed, after={TEST: 'passed'} | passed,
                                                  violations={TEST: 'negative charge', regression: 'negative charge'})))

    def test_defect_is_verified_only_by_its_own_reproduction(self):
        mine = dict(id='D-1', test=TEST, repro=REPRO, status='verified_in_trial')
        other = mine | dict(id='D-2', repro='charge(0, 1) raises')

        def state(*carried, **fields):
            return dict(changes=[repaired(**fields)], analysis=dict(defects=list(carried)))

        validate_defects(state(), dict(defects=[mine]))
        validate_defects(state(mine | dict(status='open'), other | dict(status='open')), dict(defects=[mine]))
        validate_defects(state(other), dict(defects=[other | dict(status='open')]))
        validate_defects(state(other), dict(candidates=[]))
        for current, defects in [
                (state(), [other]),
                (state(repair_kind='tests'), [mine]),
                (state(), [mine, mine | dict(id='D-2')]),
                # Rewording a carried defect, or filing it again, must not borrow the accepted reproduction.
                (state(other | dict(status='open')), [other | dict(repro=REPRO)]),
                (state(mine | dict(status='open')), [mine | dict(id='D-2')]),
                (state(mine), [mine | dict(test='unit::Cart.copy')]),
                (state(decision='revert'), [mine]),
                (state(replays=[]), [mine]),
                (state(mine | dict(replay={'fingerprint': 'another-input'})), [mine]),
                (dict(changes=[], analysis=dict(defects=[mine])), [mine])]:
            with self.subTest(defects=defects):
                self.rejects(validate_defects, current, dict(defects=defects))


if __name__ == '__main__':
    unittest.main()
