# /// script
# requires-python = ">=3.11"
# ///
"""Run the maintenance CLI against independent Git copies of a checkout calculator."""

from contextlib import chdir, redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'
sys.dont_write_bytecode = True
sys.path.insert(0, str(SKILL))
from comparison import evaluate, timing, validate_review
from evidence import read, validate_change
from report import main


# This program runs actual assertions against the price implementation in its own checkout.
CALCULATOR = 'def charge(total, amount):\n    return max(0, total - amount)\n'
CHECKS = '''from price import charge

def limit():
    assert charge(10, 12) == 0

def duplicate():
    assert charge(10, 12) == 0
'''
RUNNER = '''import sys
import checks
from xml.etree import ElementTree as xml
suite = xml.Element('testsuite', name='cart')
failed = 0
for name, case in vars(checks).items():
    if getattr(case, '__module__', None) != 'checks':
        continue
    node = xml.SubElement(suite, 'testcase', classname='Cart', name=name)
    try:
        case()
    except AssertionError:
        xml.SubElement(node, 'failure', message='charge outside allowed bound')
        failed += 1
suite.attrib.update(tests=str(len(suite)), failures=str(failed), errors='0', skipped='0')
xml.ElementTree(suite).write(sys.argv[1])
sys.exit(int(failed > 0))
'''
LIMIT = 'unit::Cart.limit'
DUP = 'unit::Cart.duplicate'
PLAN = dict(scope='checkout', conditions='price, fixed cart', required={}, protected=[LIMIT],
            suites={'unit': dict(layer='unit', format='junit', command=[sys.executable, '-B', 'run.py', '{result}'])},
            coverage={'floor': dict(scenario='checkout:01', layer='unit', observe='remaining charge >= 0',
                                    regressions=[LIMIT], tests=[LIMIT, DUP])})
REDUCE = dict(id='duplicate', goal='simplify', files=['checks.py'], change='remove duplicate zero floor case',
              reductions={DUP: dict(to=LIMIT, reason='same 10 minus 12 and zero check')})
REVIEW = {'floor': dict(status='direct', tests=[LIMIT], evidence='10 minus 12 still checks zero')}


class MaintenanceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / 'project'
        self.trial = self.root / 'trial'
        for folder in (self.project, self.trial):
            subprocess.run(['git', 'init', '-q', folder], check=True)
            for name, data in [('.gitignore', '/.work/\n'), ('price.py', CALCULATOR),
                               ('checks.py', CHECKS), ('run.py', RUNNER)]:
                (folder / name).write_text(data, encoding='utf-8')
        self.out = self.project / '.work/reports/verification-maintenance/night'
        self.change = self.out / 'duplicate/comparison.json'

    def cli(self, action, arg=None, *, expected=0, external=False, extra=()):
        args = ['night', '--' + action]
        if isinstance(arg, dict):
            data = self.root / (action + '.json')
            data.write_text(json.dumps(arg), encoding='utf-8')
            arg = data
        if arg is not None:
            args.append(str(arg))
        args.extend(extra)
        if external:
            result = subprocess.run([sys.executable, '-B', SKILL / 'report.py', *args], cwd=self.project,
                                    capture_output=True, timeout=30)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        else:
            stream = io.StringIO()
            with chdir(self.project), redirect_stderr(stream), redirect_stdout(stream):
                code = main(args)
            self.assertEqual(code, expected, (args, stream.getvalue()))

    def remove_duplicate(self):
        (self.trial / 'checks.py').write_text(CHECKS.partition('def duplicate')[0], encoding='utf-8')

    def test_reduction_requires_live_replacement_and_exact_final_input(self):
        self.cli('start', PLAN, external=True)
        self.cli('before', REDUCE)
        self.assertIn('미측정', self.change.with_suffix('.md').read_text(encoding='utf-8'))
        self.remove_duplicate()
        self.cli('after', self.trial)
        self.cli('accept', {'floor': REVIEW['floor'] | dict(status='unknown')}, expected=1)
        self.cli('accept', REVIEW)
        self.cli('finish', expected=1)
        shutil.copyfile(self.trial / 'checks.py', self.project / 'checks.py')
        self.cli('finish')
        self.cli('check', external=True)
        summary = read(self.out / 'summary.json')
        self.assertEqual(summary['analysis']['coverage'][0]['layers']['unit']['tests'], [LIMIT])
        self.assertEqual(summary['finals'][0]['runs'][0]['cases'], {'Cart.limit': 'passed'})
        self.assertIn('10 minus 12', self.change.with_suffix('.md').read_text(encoding='utf-8'))
        (self.project / 'other.py').write_text('another_change = True')
        self.cli('check', expected=2)

    def test_real_defect_requires_failure_then_recovery_and_preserves_regression(self):
        (self.project / 'price.py').write_text('def charge(total, amount):\n    return total - amount\n')
        self.cli('start', PLAN)
        self.cli('before', dict(id='repair', goal='repair', files=['price.py'], change='enforce zero floor'))
        self.cli('after', self.trial)
        self.cli('accept', {'floor': REVIEW['floor'] | dict(tests=[LIMIT, DUP])})
        self.cli('notes', {'defects': [dict(id='D-1', test=LIMIT, repro='charge(10,12)', status='fixed')]})
        shutil.copyfile(self.trial / 'price.py', self.project / 'price.py')
        self.cli('finish')
        report = read(self.out / 'repair/comparison.json')
        self.assertEqual((report['result']['before'][LIMIT], report['result']['after'][LIMIT]), ('failed', 'passed'))
        analysis = read(self.out / 'summary.json')['analysis']
        self.assertEqual(analysis['defects'][0]['id'], 'D-1')
        self.assertNotIn(LIMIT, analysis['flaky'])

    def test_tampered_log_or_declared_count_cannot_replace_the_fixed_baseline(self):
        self.cli('start', PLAN)
        self.cli('before', REDUCE)
        raw = self.out / read(self.change)['runs'][0][0]['path'] / 'result'
        for path, content in [(raw, b'<testsuite/>'), (self.change, b'{"passed":100}'),
                              (self.change.with_suffix('.md'), b'accepted')]:
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(content)
                self.cli('after', self.trial, expected=2)
                self.assertEqual(path.read_bytes(), content)
                path.write_bytes(original)
        self.change.with_suffix('.md').unlink()
        self.cli('check', expected=2)

    def test_stop_resume_and_rejected_candidate_keep_evidence(self):
        self.cli('start', PLAN)
        self.cli('before', REDUCE)
        self.cli('stop')
        self.cli('after', self.trial, expected=1)
        self.cli('resume')
        self.remove_duplicate()
        self.cli('after', self.trial)
        self.cli('reject', 'do not merge', expected=1)
        self.cli('finish')
        self.assertEqual(read(self.change)['decision'], 'revert')
        self.assertIn('do not merge', (self.out / 'summary.md').read_text(encoding='utf-8'))
        self.assertIn(DUP, read(self.change)['result']['before'])

    def test_unlisted_change_and_failed_required_command_block_completion(self):
        plan = PLAN | dict(required={'gate': [sys.executable, '-c', 'raise SystemExit(3)']})
        self.cli('start', plan)
        (self.out / 'unreported').mkdir()
        self.cli('finish', expected=2)
        (self.out / 'unreported').rmdir()
        self.cli('finish', expected=1)
        summary = read(self.out / 'summary.json')
        self.assertFalse(summary['complete'])
        self.assertEqual(summary['finals'][-1]['runs'][-1]['code'], 3)
        self.cli('check', expected=1)

    def test_partial_report_and_failed_probe_are_not_erased_by_retry(self):
        self.cli('start', PLAN)
        self.cli('probe', {'mode': 'first', 'suite': 'unit', 'command': [sys.executable, '-c', 'print(42)']}, expected=1)
        self.cli('probe', {'mode': 'retry', 'suite': 'unit'})
        self.cli('finish', expected=1)
        self.cli('close', 'first probe did not produce any XML', expected=1)
        self.assertIn('first probe', (self.out / 'summary.md').read_text(encoding='utf-8'))

    def test_real_template_contract_gets_a_missing_skip_boundary(self):
        # Exercise the actual receipt predicate used in template verification, not a calculator double.
        source = Path(__file__).with_name('formal_contract.py')
        for folder in (self.project, self.trial):
            shutil.copyfile(source, folder / source.name)
        plan = deepcopy(PLAN)
        plan['coverage']['skip'] = dict(scenario='receipts:02', layer='unit',
                                        observe='skip cannot count as a pass', tests=[])
        self.cli('start', plan)
        self.cli('before', dict(id='skip', goal='coverage', files=['checks.py'], change='check skipped evidence',
                                add={'skip': ['unit::Cart.skip']}))
        with (self.trial / 'checks.py').open('a', encoding='utf-8') as checks:
            checks.write("\nfrom formal_contract import all_passed\n\ndef skip():\n"
                         "    assert not all_passed({'a': {'status':'passed'},'b': {'status':'not_run'}})\n")
        self.cli('after', self.trial)
        self.cli('accept', {'floor': REVIEW['floor'] | dict(tests=[LIMIT, DUP]),
                            'skip': dict(status='direct', tests=['unit::Cart.skip'],
                                         evidence='one passed and one not_run must fail the receipt')})
        shutil.copyfile(self.trial / 'checks.py', self.project / 'checks.py')
        self.cli('finish')
        self.assertEqual(read(self.out / 'summary.json')['analysis']['coverage'][1]['layers']['unit']['status'], 'direct')

    def test_unplanned_source_edit_does_not_enter_an_experiment(self):
        self.cli('start', PLAN)
        self.cli('before', REDUCE)
        self.remove_duplicate()
        (self.trial / 'extra.py').write_text('extra = True')
        self.cli('after', self.trial, expected=1)
        self.assertNotIn('target', read(self.change))
        self.cli('defer', 'another file changed', expected=1)
        self.assertIn('another file changed', self.change.with_suffix('.md').read_text(encoding='utf-8'))

    def test_bad_inputs_and_old_manual_reports_do_not_create_evidence(self):
        for plan in [PLAN | dict(suites={}), dict(scope='Checkout', before={'passed': 5}),
                     PLAN | dict(suites={'unit': PLAN['suites']['unit'] | dict(result='../outside')})]:
            self.cli('start', plan, expected=2)
        original = self.root / 'start.json'
        original.write_text('{"scope":"a","scope":"b"}')
        self.cli('start', original, expected=2)
        self.assertFalse(self.out.exists())


class ComparisonTest(unittest.TestCase):
    @staticmethod
    def batch(side, duration, tests, **changes):
        return [dict(suite='unit', side=side, elapsed_ms=duration, cases=tests, workload={},
                     interruption=None, code=0, warmup=False, reused=False) | changes]

    def test_speed_requires_separate_ranges_and_pairs_of_equal_work(self):
        self.assertEqual(timing([90, 100, 110], [89, 99, 120], 'speed'), '편차와 구별 불가')
        self.assertEqual(timing([10, 11, 12], [30, 31, 32], 'speed'), '악화')
        self.assertEqual(timing([10], [1], 'speed'), '측정 부족')
        change = dict(id='go', change='faster setup', files=['checks.py'], goal='speed')
        validate_change(PLAN, change)
        cases = {'Cart.limit': 'passed', 'Cart.duplicate': 'passed'}
        a = self.batch('before', 100, cases)
        b = self.batch('after', 40, cases)
        rounds = [a, b] * 3
        good = evaluate(PLAN, change, rounds)
        self.assertEqual(good['timing'], '단축')
        self.assertFalse(good['issues'])
        for altered in [[a, a, b, b, a, b], [a, b], [a, b, a],
                        *[[a, [b[0] | change]] * 3 for change in [dict(reused=True), dict(code=2),
                          dict(workload={'Cart.limit': {'cases': 1}}), dict(cases={'Cart.limit': 'passed'}),
                          dict(cases={'Cart.limit': 'skipped'}), dict(cases={'Cart.limit': 'flaky'})]]]:
            self.assertTrue(evaluate(PLAN, change, altered)['issues'])

    def test_every_removed_and_protected_test_requires_an_actual_witness(self):
        a = self.batch('before', 200, {'Cart.limit': 'passed', 'Cart.duplicate': 'passed', 'other': 'passed'})
        b = self.batch('after', 100, {'Cart.limit': 'passed', 'other-new': 'passed'})
        result = evaluate(PLAN, REDUCE | dict(rounds=1), [a, b])
        self.assertIn('unit::other', str(result['issues']))
        a[0]['cases'].pop('other')
        for repl in [{}, {DUP: dict(to='unit::absent', reason='same')}, {LIMIT: dict(to=DUP, reason='same')}]:
            result = evaluate(PLAN, REDUCE | dict(rounds=1, reductions=repl), [a, b])
            self.assertTrue(result['issues'])

    def test_same_id_with_unknown_observation_or_wrong_boundary_cannot_pass(self):
        result = {'coverage': {'floor': dict(tests=[LIMIT])}}
        for change in [dict(status='partial'), dict(evidence='미확인'), dict(tests=[DUP])]:
            with self.assertRaises(ValueError):
                validate_review(result, {'floor': REVIEW['floor'] | change})
        plan = deepcopy(PLAN)
        plan['suites']['browser'] = dict(layer='e2e')
        plan['coverage']['floor'].update(layer='e2e', tests=['browser::recover'])
        before = self.batch('before', 200, {'Cart.limit': 'passed'})
        before.append(before[0] | dict(suite='browser', cases={'recover': 'passed'}))
        after = self.batch('after', 10, {'Cart.limit': 'passed'})
        after.append(after[0] | dict(suite='browser', cases={'login': 'passed'}))
        change = REDUCE | dict(rounds=1, reductions={'browser::recover': dict(to=LIMIT, reason='cheaper')})
        self.assertIn('관찰 계층', str(evaluate(plan, change, [before, after])['issues']))


if __name__ == '__main__':
    unittest.main()
