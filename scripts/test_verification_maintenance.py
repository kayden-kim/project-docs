# /// script
# requires-python = ">=3.11"
# ///
"""Run the maintenance CLI against independent Git copies of a checkout calculator."""

from contextlib import chdir, redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta, timezone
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
from report import main, summarize_run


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
        xml.SubElement(node, 'failure', type='AssertionError', message='charge outside allowed bound')
        failed += 1
suite.attrib.update(tests=str(len(suite)), failures=str(failed), errors='0', skipped='0')
xml.ElementTree(suite).write(sys.argv[1])
sys.exit(int(failed > 0))
'''
LIMIT = 'unit::Cart.limit'
DUP = 'unit::Cart.duplicate'
PLAN = dict(scope='checkout', conditions='price, fixed cart', required={}, protected=[LIMIT],
            permissions=dict(tests=['checks.py'], product=['price.py'], approval='checkout zero floor repair'),
            suites={'unit': dict(layer='unit', format='junit', command=[sys.executable, '-B', 'run.py', '{result}'])},
            coverage={'floor': dict(scenario='checkout:01', layer='unit', observe='remaining charge >= 0',
                                    regressions=[LIMIT], tests=[LIMIT, DUP])})
REDUCE = dict(id='duplicate', goal='simplify', files=['checks.py'], change='remove duplicate zero floor case',
              reductions={DUP: dict(to=LIMIT, reason='same 10 minus 12 and zero check')})
REVIEW = {'floor': dict(status='direct', tests=[LIMIT], evidence='10 minus 12 still checks zero')}
REPAIR = dict(id='repair', goal='repair', files=['price.py'], change='enforce zero floor',
              replays={t: dict(rule='floor', input='cart.json', repro='charge(10,12)', violation='charge outside allowed bound',
                               command=[sys.executable, '-B', 'reproduce.py', '{result}', '{input}', t.split('::')[1]])
                       for t in [LIMIT, DUP]})
REPRODUCE = '''import json
import sys
from pathlib import Path
from price import charge
output, source, test = sys.argv[1:]
failed = charge(*json.loads(Path(source).read_text())) != 0
body = '<failure type="AssertionError" message="charge outside allowed bound"/>' if failed else ''
Path(output).write_text(f'<testsuite tests="1" failures="{int(failed)}"><testcase name="{test}">{body}</testcase></testsuite>')
sys.exit(int(failed))
'''


def grant(project, run, plan, **overrides):
    permissions = plan.get('permissions', {})
    document = dict(project=str(project), scope=plan['scope'], purpose=plan.get('purpose', 'operation'),
                    deadline=(datetime.now(timezone.utc) + timedelta(hours=7)).isoformat(), seconds=21600,
                    reduce=True, protected=plan.get('protected', []), suites=plan['suites'], required=plan['required'],
                    extra_commands=[row['command'] for row in REPAIR['replays'].values()] +
                                   [[sys.executable, '-c', 'print(42)']])
    document.update({k: permissions[k] for k in ('tests', 'product', 'approval') if k in permissions})
    document.update({k: plan[k] for k in ('known_failures', 'condition_approvals', 'scope_approval',
                                           'scope_sources', 'exceptions', 'minimums') if k in plan})
    path = project.parent / '.maintenance-grants' / project.name / (run + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document | overrides), encoding='utf-8')
    return path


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
                               ('cart.json', '[10,12]'), ('reproduce.py', REPRODUCE),
                               ('checks.py', CHECKS), ('run.py', RUNNER)]:
                (folder / name).write_text(data, encoding='utf-8')
        self.out = self.project / '.work/reports/verification-maintenance/night'
        self.change = self.out / 'duplicate/comparison.json'

    def cli(self, action, arg=None, *, expected=0, external=False, extra=(), run='night'):
        args = [run, '--' + action]
        if action in ('start', 'observe') and expected != 2 and isinstance(arg, dict):
            grant(self.project, run, arg, **getattr(self, 'delegated', {}))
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
        self.cli('before', {key: value for key, value in REPAIR.items() if key != 'replays'}, expected=1)
        self.cli('before', REPAIR)
        self.cli('after', self.trial)
        self.cli('accept', {'floor': REVIEW['floor'] | dict(tests=[LIMIT, DUP])})
        defect = dict(id='D-1', test=LIMIT, repro='charge(10,12)')
        self.cli('notes', {'defects': [dict(defect, status='fixed')]}, expected=1)
        self.cli('notes', {'defects': [dict(defect, status='verified_in_trial', repro='charge(1,2)')]}, expected=1)
        self.cli('notes', {'defects': [dict(defect, status='verified_in_trial')]})
        shutil.copyfile(self.trial / 'price.py', self.project / 'price.py')
        self.cli('finish')
        before = read(self.out / 'summary.json')
        self.assertFalse(before['complete'])
        self.assertEqual([item['test'] for item in before['finals'][-1]['replays']], [LIMIT, DUP])
        self.assertEqual(before['analysis']['unresolved'], ['D-1'])
        self.assertEqual(before['analysis']['defects'][0]['status'], 'verified_in_trial')
        self.cli('check')
        report = read(self.out / 'repair/comparison.json')
        self.assertEqual((report['result']['before'][LIMIT], report['result']['after'][LIMIT]), ('failed', 'passed'))
        analysis = read(self.out / 'summary.json')['analysis']
        self.assertEqual(analysis['defects'][0]['id'], 'D-1')
        self.assertEqual(analysis['defects'][0]['status'], 'fixed')
        self.assertEqual(analysis['defects'][0]['replay']['fingerprint'], report['replays'][0]['witness']['fingerprint'])
        self.assertFalse(analysis['unresolved'])
        self.assertNotIn(LIMIT, analysis['flaky'])

    def test_adding_a_regression_requires_the_same_violation_with_only_the_test_on_the_defect(self):
        (self.project / 'price.py').write_text('def charge(total, amount):\n    return total - amount\n')
        red = self.root / 'red'
        shutil.copytree(self.project, red)
        check = CHECKS + '\ndef exact_floor():\n    assert charge(10, 12) == 0\n'
        for root in (red, self.trial):
            (root / 'checks.py').write_text(check)
        change = deepcopy(REPAIR)
        change['files'].append('checks.py')
        change['replays'][LIMIT]['regression'] = 'unit::Cart.exact_floor'
        self.cli('start', PLAN)
        self.cli('before', change)
        self.cli('after', self.trial, expected=1)
        self.cli('after', self.trial, extra=('--red', str(self.trial)), expected=1)
        self.cli('after', self.trial, extra=('--red', str(red)))
        self.cli('accept', {'floor': REVIEW['floor'] | dict(tests=[LIMIT, DUP])})
        for name in change['files']:
            shutil.copyfile(self.trial / name, self.project / name)
        self.cli('finish')
        self.cli('check')
        record = read(self.out / 'repair/comparison.json')
        self.assertEqual(record['red_runs'][0]['violations']['Cart.exact_floor'], 'charge outside allowed bound')
        self.assertEqual(record['result']['after']['unit::Cart.exact_floor'], 'passed')

    def test_mixed_repair_cannot_weaken_either_existing_assertions_or_the_reproducer(self):
        (self.project / 'price.py').write_text('def charge(total, amount):\n    return total - amount\n')
        plan = deepcopy(PLAN)
        plan['permissions']['tests'].append('reproduce.py')
        for run, filename, content in [
                ('same-id', 'checks.py', CHECKS.replace('== 0', '<= 0')),
                ('replay', 'reproduce.py', REPRODUCE.replace('!= 0', '> 0'))]:
            with self.subTest(run):
                trial, red = self.root / run, self.root / (run + '-red')
                shutil.copytree(self.trial, trial)
                shutil.copytree(self.project, red, ignore=shutil.ignore_patterns('.work'))
                for root in (red, trial):
                    (root / filename).write_text(content)
                self.cli('start', plan, run=run)
                self.cli('before', REPAIR | dict(files=['price.py', filename]), run=run)
                self.cli('after', trial, run=run, expected=1)
                self.cli('after', trial, run=run, expected=1, extra=('--red', str(red)))
                self.cli('accept', {'floor': REVIEW['floor'] | dict(tests=[LIMIT, DUP])}, run=run, expected=1)
                report = read(self.out.parent / run / 'repair/comparison.json')
                self.assertEqual(report['decision'], 'open')
                if run == 'same-id':
                    self.assertEqual(report['red_runs'][0]['cases']['Cart.limit'], 'passed')
                else:
                    replay = next(item for item in report['replays'] if item['side'] == 'red')
                    self.assertEqual(replay['run']['cases']['Cart.limit'], 'passed')
                self.cli('close', 'lost original violation', run=run, expected=1)

    def test_execution_errors_and_unrelated_assertions_cannot_prove_a_repair(self):
        (self.project / 'price.py').write_text('def charge(total, amount):\n    return total - amount\n')
        for run, marker in [('setup', 'error message="charge outside allowed bound"'),
                            ('unrelated', 'failure type="AssertionError" message="different assertion"')]:
            (self.project / 'reproduce.py').write_text(REPRODUCE.replace(
                'failure type="AssertionError" message="charge outside allowed bound"', marker))
            self.cli('start', PLAN, run=run)
            self.cli('before', REPAIR, run=run, expected=1)
            self.cli('reject', 'not a counterexample', run=run, expected=1)
            self.cli('close', 'fix test setup', run=run, expected=1)
            report = read(self.out.parent / run / 'repair/comparison.json')
            self.assertEqual(report['decision'], 'revert')
            self.assertFalse(report['runs'])
            receipt = report['replays'][0]['run']
            self.assertEqual(receipt['cases']['Cart.limit'], 'error' if run == 'setup' else 'failed')
            self.assertNotEqual(receipt.get('violations', {}).get('Cart.limit'), REPAIR['replays'][LIMIT]['violation'])

    def test_rejected_trial_pass_does_not_clear_a_product_failure(self):
        (self.project / 'price.py').write_text('def charge(total, amount):\n    return total - amount\n')
        self.cli('start', PLAN)
        self.cli('before', REPAIR)
        self.cli('after', self.trial)
        self.cli('reject', 'unapproved behavior', expected=1)
        self.cli('close', 'handoff', expected=1)
        self.cli('start', PLAN, run='next')
        tests = read(self.out.parent / 'next/summary.json')['analysis']['tests']
        previous = {row['test']: row['previous']['verdict'] for row in tests}
        self.assertEqual(previous, {LIMIT: 'failed', DUP: 'failed'})

    def test_dropping_one_protected_condition_is_visible_even_when_both_shared_the_same_test(self):
        original = deepcopy(PLAN)
        original['coverage']['negative'] = dict(original['coverage']['floor'], observe='negative value rejected')
        self.cli('start', original)
        self.cli('finish')
        self.cli('check')
        changed_host = PLAN | dict(conditions='price, new CI image')
        self.cli('start', changed_host, run='narrow')
        self.cli('finish', run='narrow', expected=1)
        report = read(self.out.parent / 'narrow/summary.json')
        self.assertEqual(report['summary']['condition_base'], 'night')
        self.assertEqual(report['analysis']['compared_runs'], 0)
        self.assertFalse(report['ready'])
        self.assertIn('negative', report['status'])
        self.cli('close', 'missing approval', run='narrow', expected=1)
        self.cli('start', changed_host | dict(condition_approvals={'negative': 'decision 101'}), run='approved')
        self.cli('finish', run='approved')
        self.cli('check', run='approved')

    def test_unchanged_review_binds_only_the_submitted_conditions_without_a_trial_or_an_extra_command(self):
        plan = deepcopy(PLAN)
        plan.pop('permissions')
        plan['coverage']['other'] = dict(scenario='checkout:02', layer='unit', tests=[DUP], observe='second check')
        review = {'floor': REVIEW['floor'] | dict(tests=[LIMIT, DUP])}
        self.cli('start', plan)
        self.cli('review', review, expected=2)
        self.cli('finish')
        for invalid in ({}, REVIEW, {'missing': review['floor']}, {'floor': review['floor'] | dict(evidence='')}):
            self.cli('review', invalid, expected=2)
        (self.project / 'checks.py').write_text(CHECKS.replace('== 0', '<= 0'))
        self.cli('review', review, expected=2)
        (self.project / 'checks.py').write_text(CHECKS)
        self.cli('review', review)
        self.cli('review', review, expected=2)
        self.assertFalse(read(self.out / 'summary.json')['summary']['attestations'])
        self.cli('check')
        state = read(self.out / 'summary.json')
        self.assertEqual([r['sequence'] for attempt in state['finals'] for r in attempt['runs']], [1])
        self.assertEqual(state['summary']['operations']['changes'], [])
        self.assertEqual(state['summary']['measurements'], [])
        self.assertEqual({row['scenario']: row['status'] for row in state['summary']['coverage']},
                         {'checkout:01': 'direct', 'checkout:02': 'partial'})
        self.assertEqual(state['summary']['attestations']['floor']['change'], '--review')
        self.cli('start', plan | dict(conditions='new host'), run='another')
        self.cli('finish', run='another')
        self.cli('check', run='another')
        self.assertFalse(read(self.out.parent / 'another/summary.json')['summary']['attestations'])

    def test_gate_rechecks_the_same_final_run_without_executing_the_command_twice(self):
        for run, additional, code in [('ok', [], 0), ('missing', ['Cart.missing'], 1)]:
            step = dict(kind='tests', format='junit', tests=['Cart.limit', *additional],
                        command=PLAN['suites']['unit']['command'])
            self.cli('start', PLAN | dict(required={'gate': step}), run=run)
            self.cli('finish', run=run, expected=code)
            self.cli('check', run=run, expected=code)
            report = read(self.out.parent / run / 'summary.json')
            last = report['finals'][-1]
            self.assertEqual(last['shared'], {'gate': 'unit'})
            self.assertEqual([r['suite'] for r in last['runs']], ['unit'])
            self.assertEqual(report['complete'], not code)
            if code:
                self.assertIn('Cart.missing', report['status'])

    def test_two_independent_defects_need_two_reproductions_and_a_clean_final_suite(self):
        # The two product paths share a runner but have disjoint observation conditions.
        plan = deepcopy(PLAN)
        plan['coverage']['floor']['tests'] = [LIMIT]
        plan['coverage']['second'] = dict(scenario='checkout:02', layer='unit', observe='zero after second charge', tests=[DUP])
        plan['known_failures'] = {DUP: 'charge outside allowed bound'}
        second = self.root / 'second'
        shutil.copytree(self.trial, second)
        for root in (self.project, self.trial, second):
            (root / 'checks.py').write_text(CHECKS.replace('duplicate():\n    assert charge(10, 12)',
                                                           'duplicate():\n    assert charge(11, 12)'))
            (root / 'second.json').write_text('[11,12]')
        (self.project / 'price.py').write_text('def charge(total, amount):\n    return total - amount\n')
        (self.trial / 'price.py').write_text('def charge(total, amount):\n    return 0 if total == 10 else total - amount\n')
        self.cli('start', plan)
        self.cli('before', REPAIR | dict(replays={LIMIT: REPAIR['replays'][LIMIT]}))
        self.cli('after', self.trial)
        self.cli('accept', REVIEW)
        first = read(self.out / 'repair/comparison.json')
        self.assertEqual(first['result']['outstanding'], plan['known_failures'])
        self.assertEqual(first['result']['after'][DUP], 'failed')
        self.cli('finish', expected=1)
        replay = REPAIR['replays'][DUP] | dict(rule='second', input='second.json', repro='charge(11,12)')
        self.cli('before', REPAIR | dict(id='second', replays={DUP: replay}))
        self.cli('after', second)
        self.cli('accept', REVIEW | dict(second=dict(status='direct', tests=[DUP], evidence='11 minus 12 is zero')))
        shutil.copyfile(second / 'price.py', self.project / 'price.py')
        self.cli('finish')
        self.cli('check')
        final = read(self.out / 'summary.json')['finals'][-1]
        self.assertEqual([item['test'] for item in final['replays']], [LIMIT, DUP])
        self.assertEqual(final['runs'][0]['cases'], {'Cart.limit': 'passed', 'Cart.duplicate': 'passed'})

    def test_confirmed_coverage_survives_an_interruption_but_not_a_different_assertion(self):
        self.cli('start', PLAN)
        self.cli('before', REDUCE)
        self.remove_duplicate()
        self.cli('after', self.trial)
        self.cli('accept', REVIEW)
        report = self.change.with_suffix('.md')
        self.assertIn('채택 후보', report.read_text(encoding='utf-8'))
        shutil.copyfile(self.trial / 'checks.py', self.project / 'checks.py')
        self.cli('finish')
        self.cli('check')
        self.assertIn('채택 · 최종 적용 확인', report.read_text(encoding='utf-8'))
        plan = deepcopy(PLAN)
        plan['coverage']['floor']['tests'] = [LIMIT]
        self.cli('start', plan, run='interrupted')
        self.cli('close', 'handoff', run='interrupted', expected=1)
        for key, status in [('again', 'direct'), ('changed', 'partial')]:
            if key == 'changed':
                plan['coverage']['floor']['observe'] = 'discount refused with a specific code'
                plan['condition_approvals'] = {'floor': 'approved new rejection code'}
            self.cli('start', plan, run=key)
            self.cli('finish', run=key)
            self.cli('check', run=key)
            summary = read(self.out.parent / key / 'summary.json')['summary']
            self.assertEqual(summary['coverage'][0]['status'], status)
            if status == 'direct':
                self.assertEqual(summary['attestations']['floor']['run'], 'night')

    def test_passing_retry_without_first_execution_cannot_certify_or_optimize(self):
        self.cli('start', PLAN)
        self.cli('probe', {'mode': 'retry', 'suite': 'unit'})
        self.cli('finish', expected=1)
        self.cli('check', expected=1)
        self.assertIn(LIMIT, read(self.out / 'summary.json')['analysis']['flaky'])

    def test_selected_experiment_cannot_shrink_a_different_suite_at_final(self):
        plan = deepcopy(PLAN)
        plan['impact'] = {'checks.py': ['unit']}
        # A bad impact declaration: another suite also invokes these checks.
        plan['suites']['api'] = dict(plan['suites']['unit'], layer='integration',
                                     command=[*plan['suites']['unit']['command'], 'api'])
        self.cli('start', plan)
        self.cli('before', dict(REDUCE, suites=['unit']))
        self.remove_duplicate()
        self.cli('after', self.trial)
        self.cli('accept', REVIEW)
        self.assertEqual([[r['suite'] for r in batch] for batch in read(self.change)['runs']], [['unit'], ['unit']])
        shutil.copyfile(self.trial / 'checks.py', self.project / 'checks.py')
        self.cli('finish', expected=1)
        summary = read(self.out / 'summary.json')
        self.assertIn('api', summary['status'])
        self.assertFalse(summary['ready'])
        self.assertEqual([r['suite'] for r in summary['finals'][0]['runs']], ['unit', 'api'])
        self.assertEqual(sum(summary['summary']['cost']['commands'].values()), summary['summary']['command_ms'])

    def test_new_candidate_must_start_with_the_preceding_candidates_exact_result(self):
        for folder in (self.project, self.trial):
            runner = RUNNER.replace('failed = 0', '''from pathlib import Path
marker = Path('.work/first')
marker.parent.mkdir(exist_ok=True)
if not marker.exists():
    xml.SubElement(suite, 'testcase', name='dynamic')
    marker.touch()
failed = 0''')
            (folder / 'run.py').write_text(runner)
        self.cli('start', PLAN)
        self.cli('before', REDUCE)
        self.remove_duplicate()
        self.cli('after', self.trial)
        self.cli('accept', REVIEW)
        self.cli('before', dict(id='second', goal='coverage', files=['checks.py'], change='add floor edge',
                                add={'floor': ['unit::Cart.more']}), expected=1)
        summary = read(self.out / 'summary.json')
        self.assertIn('직전 검증', summary['status'])

    def test_a_rejected_trial_does_not_erase_the_original_suite_collection(self):
        runner = RUNNER.replace('failed = 0', '''from pathlib import Path
marker = Path('.work/first')
if not marker.exists():
    xml.SubElement(suite, 'testcase', name='dynamic')
    marker.touch()
failed = 0''')
        (self.project / 'run.py').write_text(runner)
        self.cli('start', PLAN)
        self.cli('before', REDUCE)
        self.cli('reject', 'do not remove duplicate', expected=1)
        self.cli('finish', expected=1)
        report = read(self.out / 'summary.json')
        self.assertIn('dynamic', report['status'])
        self.assertFalse(report['ready'])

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
        plan = PLAN | dict(required={'gate': dict(kind='command', command=[sys.executable, '-c', 'raise SystemExit(3)'])})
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
        self.cli('check')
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

    def test_unapplied_repair_cannot_resolve_a_defect_in_the_next_run(self):
        (self.project / 'price.py').write_text('def charge(total, amount):\n    return total - amount\n')
        self.cli('start', PLAN)
        self.cli('before', REPAIR)
        self.cli('after', self.trial)
        self.cli('accept', {'floor': REVIEW['floor'] | dict(tests=[LIMIT, DUP])})
        self.cli('notes', {'defects': [dict(id='D-1', test=LIMIT, repro='charge(10,12)', status='verified_in_trial')]})
        self.cli('finish', expected=1)
        self.cli('close', 'not applied', expected=1)
        self.assertIn('중단 · 최종 적용 미확인', (self.out / 'repair/comparison.md').read_text(encoding='utf-8'))
        self.cli('start', PLAN, run='next')
        analysis = read(self.out.parent / 'next/summary.json')['analysis']
        self.assertEqual(analysis['unresolved'], ['D-1'])
        self.assertEqual(analysis['defects'][0]['status'], 'verified_in_trial')

    def test_same_candidate_with_new_change_id_needs_new_evidence(self):
        self.cli('start', PLAN)
        self.cli('before', REDUCE)
        self.cli('defer', 'shared fixture', expected=1)
        self.cli('close', 'handoff', expected=1)
        (self.project / 'unrelated.txt').write_text('unrelated')
        self.cli('start', PLAN, run='next')
        self.cli('before', dict(REDUCE, id='other-name'), run='next', expected=1)
        change = dict(REDUCE, id='second-try', candidate='duplicate')
        self.cli('before', change, run='next', expected=1)
        out = self.out.parent / 'next'
        self.assertEqual(list((out / 'raw').iterdir()), [])
        self.assertEqual(read(out / 'summary.json')['analysis']['deferred'], ['duplicate'])
        changed = dict(id='duplicate', kind='cost', status='open', reason='fixture isolated', fingerprint='fixture-v2')
        self.cli('notes', dict(candidates=[changed]), run='next')
        self.cli('before', change, run='next')
        self.assertEqual(read(out / 'second-try/comparison.json')['result']['before'][LIMIT], 'passed')

    def test_probe_and_change_are_reported_in_launch_order(self):
        self.cli('start', PLAN)
        self.cli('probe', {'mode': 'first', 'suite': 'unit'})
        self.cli('before', REDUCE)
        self.cli('probe', {'mode': 'isolated', 'suite': 'unit'})
        tests = read(self.out / 'summary.json')['analysis']['tests']
        observed = next(t for t in tests if t['test'] == LIMIT)['observations']
        self.assertEqual([r['mode'] for r in observed], ['first', 'suite', 'isolated'])

    def test_lost_raw_after_interruption_allows_only_unfinished_close(self):
        self.cli('start', PLAN)
        self.cli('before', REDUCE)
        journal = self.project / '.work/verification-maintenance/night.json'
        state = read(journal)
        state['interrupted'] = True
        damaged = json.dumps(state)
        journal.write_text(damaged)
        raw = self.out / read(self.change)['runs'][0][0]['path'] / 'result'
        raw.unlink()
        self.cli('resume', expected=2)
        self.cli('close', 'missing receipt', expected=1)
        self.assertEqual(journal.read_text(), damaged)
        self.assertIn('missing receipt', (self.out / 'interrupted.md').read_text(encoding='utf-8'))
        self.cli('check', expected=2)
        self.cli('start', PLAN, run='next')

    def test_unknown_journal_version_cannot_resume_or_feed_history(self):
        self.cli('start', PLAN)
        journal = self.project / '.work/verification-maintenance/night.json'
        journal.write_text(json.dumps(dict(read(journal), version=999)))
        self.cli('resume', expected=2)
        self.cli('close', 'unknown format', expected=1)
        self.cli('start', PLAN, run='next')
        self.assertEqual(read(self.out.parent / 'next/summary.json')['analysis']['compared_runs'], 0)

    def test_grouped_successful_exit_without_mandatory_case_is_not_completion(self):
        tests = dict(kind='tests', format='junit', tests=['Cart.missing'],
                     command=[sys.executable, '-B', 'run.py', '{result}', 'mandatory'])
        plan = PLAN | dict(required={'release': dict(kind='group', steps={
            'build': dict(kind='command', command=[sys.executable, '-B', '-c', 'import price']), 'api': tests})})
        self.cli('start', plan)
        self.cli('finish', expected=1)
        self.cli('check', expected=1)
        summary = read(self.out / 'summary.json')
        self.assertFalse(summary['ready'])
        gates = summary['finals'][-1]['runs'][1:]
        self.assertEqual([r['code'] for r in gates], [0, 0])
        self.assertIn('Cart.missing', gates[1]['error'])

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

    def test_payback_counts_only_measured_commands_and_excludes_resumed_work(self):
        from portfolio import estimate_savings
        cases = {'Cart.limit': 'passed', 'Cart.duplicate': 'passed'}
        runs = [self.batch(side, ms, cases, tree=side, sequence=n, warmup=n < 2)
                for n, (side, ms) in enumerate([('before', 200), ('after', 120)]
                                                + [('before', 100), ('after', 50)] * 3)]
        row = dict(change={'goal': 'speed', 'id': 'limit'}, decision='keep', target='after', runs=runs,
                   suites=['unit'], review={'floor': dict(evidence='fixed cart')},
                   candidate={'id': 'limit', 'frequency': 10},
                   result=dict(coverage=PLAN['coverage'], after=cases, times={'before': [100]*3, 'after': [50]*3}))
        final = self.batch('final', 60, cases, tree='after', sequence=8)
        state = dict(id='trial', changes=[row], plan=PLAN, initial='before', started='2027-01-01T00:00:00+00:00',
                     updated='2027-01-01T01:00:00+00:00', complete=True, finals=[{'runs': final}], machine=[],
                     cost={}, probes=[], defects=[], candidates=[])
        item = estimate_savings(summarize_run(state))[0]
        self.assertEqual((item['investment_ms'], item['daily_saved_ms'], item['payback_days']), (770, 500, 1.54))
        row['resumed'] = True
        item = estimate_savings(summarize_run(state))[0]
        self.assertIsNone(item['payback_days'])
        self.assertEqual(item['daily_saved_ms'], 500)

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

    # The fields that scripts/formal_contract.py accepts, plus `collected` and `test_ids` from the receipt reader.
    CHECK = 'check::orders/refund'
    GENERATED = {'cases': 1000, 'rejected': 4, 'class_hits': {'retry': 300, 'partial': 80}, 'max_sequence': 12,
                 'sequence_limit': 20, 'concurrency': 3, 'test_cases': {'t.cancel': 400, 't.refund': 600},
                 'test_class_hits': {'t.cancel': {'retry': 100}, 't.refund': {'retry': 200, 'partial': 80}},
                 'children': [{'kind': 'build', 'id': 'jar'}, {'kind': 'scenario', 'id': 'late', 'count': 5}],
                 'collected': 2, 'test_ids': ['t.cancel', 't.refund']}
    MODEL = {'states': 310, 'depth': 12, 'depth_limit': 20, 'state_hits': {'retried': 9}, 'collected': 1,
             'checked_predicates': ['NoDoublePay', 'RetryEnds'], 'bounds': 'orders 2, requests 3'}

    def compare(self, goal, before, after, *, minimums=None, kind='property', failed=False, **change):
        """Evaluate one change of a single property or formal check from its measured workloads."""
        plan = dict(suites={'check': dict(layer=kind)}, protected=[], minimums={self.CHECK: minimums} if minimums else {},
                    coverage={'refund': dict(scenario='refund:01', layer=kind, observe='one refund', tests=[self.CHECK],
                                             regressions=[self.CHECK] if failed else [])})
        if goal == 'simplify':
            change.setdefault('reductions', {self.CHECK: dict(to=self.CHECK, reason='fewer equal inputs')})
        rounds = 3 if goal == 'speed' else 1
        a = self.batch('before', 100, {'orders/refund': 'failed' if failed else 'passed'}, suite='check',
                       code=int(failed), workload={'orders/refund': before} if before else {})
        b = self.batch('after', 40, {'orders/refund': 'passed'}, suite='check',
                       workload={'orders/refund': after} if after else {})
        return evaluate(plan, dict(goal=goal, rounds=rounds) | change, [a, b] * rounds)

    def test_speed_of_a_generated_check_needs_the_same_known_volume(self):
        self.assertEqual(self.compare('speed', self.GENERATED, self.GENERATED)['issues'], [])
        # Kotest and other JUnit reports show that the property passed, not how many inputs it judged.
        for kind in ('property', 'formal'):
            for work in ({}, {'collected': 1}):
                self.assertIn('판정량 미확인', str(self.compare('speed', work, work, kind=kind)['issues']))
        for change in [dict(cases=1001), dict(rejected=5), dict(max_sequence=13)]:
            self.assertIn('작업량 불일치',
                          str(self.compare('speed', self.GENERATED, self.GENERATED | change)['issues']))

    def test_simplifying_a_check_in_place_cannot_lose_what_it_measured(self):
        from formal_contract import validate_workload
        for work in (self.GENERATED, self.MODEL):
            timed = {k: v for k, v in work.items() if k not in ('collected', 'test_ids')}
            if 'children' in timed:
                timed['children'] = [child | dict(duration_ns=1) for child in timed['children']]
            validate_workload(timed, 'fixture')
        # Removing a repeated build or filtering fewer inputs is the intended saving.
        cheaper = self.GENERATED | dict(rejected=0, children=self.GENERATED['children'][1:])
        self.assertEqual(self.compare('simplify', self.GENERATED, cheaper)['issues'], [])
        cases = [(self.GENERATED, change) for change in [
            dict(cases=999), dict(class_hits={'retry': 380}), dict(class_hits={'retry': 380, 'partial': 0}),
            dict(test_ids=['t.refund', 't.other']), dict(test_cases={'t.cancel': 1, 't.refund': 999}),
            dict(test_class_hits={'t.cancel': {'retry': 0}, 't.refund': {'retry': 300, 'partial': 80}}),
            dict(max_sequence=3), dict(sequence_limit=12), dict(concurrency=1), dict(collected=1), dict(children=[])]]
        cases += [(self.MODEL, change) for change in [
            dict(states=300), dict(depth=11), dict(depth_limit=12), dict(state_hits={'retried': 0}),
            dict(checked_predicates=['NoDoublePay']), dict(bounds='orders 2, requests 1')]]
        for before, change in cases:
            with self.subTest(change=change):
                issues = self.compare('simplify', before, before | change)['issues']
                self.assertEqual(len(issues), 1, issues)
                self.assertIn(next(iter(change)), issues[0])
        self.assertIn('미확인', str(self.compare('simplify', {}, {})['issues']))

    def test_only_a_floor_fixed_in_the_plan_allows_less_exploration(self):
        floor = {'states': 200, 'depth': 10}
        smaller = self.MODEL | floor
        result = self.compare('simplify', self.MODEL, smaller, minimums=floor, kind='formal')
        self.assertEqual(result['issues'], [])
        self.assertIn('states 310 → 200', str(result['reduced']))
        for minimums, after in [(None, smaller), ({'states': 200}, smaller), (floor, smaller | dict(states=199)),
                                (floor, smaller | dict(state_hits={'retried': 8})),
                                (floor, {k: v for k, v in smaller.items() if k != 'depth'}),
                                (floor | {'checked_predicates': ['NoDoublePay']},
                                 smaller | dict(checked_predicates=['NoDoublePay']))]:
            with self.subTest(minimums=minimums, after=after):
                self.assertTrue(self.compare('simplify', self.MODEL, after, minimums=minimums, kind='formal')['issues'])
        # The floor belongs to the reduced check. Another goal or an undeclared reduction cannot use it.
        for goal, change in [('coverage', dict(add={'refund': [self.CHECK]})), ('simplify', dict(reductions={}))]:
            self.assertIn('states 310 → 200', str(self.compare(goal, self.MODEL, smaller, minimums=floor,
                                                             kind='formal', **change)['issues']))

    def test_replacement_check_must_measure_at_least_as_much(self):
        plan = dict(suites={'check': dict(layer='property')},
                    coverage={'refund': dict(layer='property', tests=[self.CHECK, 'check::orders/copy'])})
        change = dict(goal='simplify', rounds=1,
                      reductions={'check::orders/copy': dict(to=self.CHECK, reason='same inputs and balance check')})
        kept = {'cases': 100, 'class_hits': {'retry': 30}, 'collected': 1, 'test_ids': ['t.refund']}
        for copy, accepted in [(dict(test_ids=['t.copy']), True), (dict(test_ids=['t.copy'], cases=101), False),
                               (dict(test_ids=['t.copy'], class_hits={'partial': 1}), False),
                               (dict(test_ids=['t.copy', 't.extra']), False),
                               (dict(test_ids=['t.copy'], test_class_hits={'t.copy': {'retry': 30}}), False)]:
            before = self.batch('before', 90, {'orders/refund': 'passed', 'orders/copy': 'passed'}, suite='check',
                                workload={'orders/refund': kept, 'orders/copy': kept | copy})
            after = self.batch('after', 50, {'orders/refund': 'passed'}, suite='check', workload={'orders/refund': kept})
            with self.subTest(copy=copy):
                self.assertEqual(not evaluate(plan, change, [before, after])['issues'], accepted)

    def test_repaired_check_must_finish_the_exploration_that_failure_cut_short(self):
        early = {'cases': 37, 'class_hits': {'retry': 2}, 'sequence_limit': 20, 'collected': 1,
                 'test_ids': ['t.refund']}
        full = early | {'cases': 1000, 'class_hits': {'retry': 310}}
        floor = {'cases': 1000}
        self.assertEqual(self.compare('repair', early, full, minimums=floor, failed=True)['issues'], [])
        for minimums, after in [(None, full), (None, early), (floor, full | dict(cases=999)), (floor, {}),
                                (floor, full | dict(class_hits={'retry': 0})), (floor, full | dict(test_ids=['t.other'])),
                                (floor | {'sequence_limit': 5}, full | dict(sequence_limit=5))]:
            with self.subTest(minimums=minimums, after=after):
                self.assertTrue(self.compare('repair', early, after, minimums=minimums, failed=True)['issues'])
        # Shrinking can make a failing run judge more inputs than the plan asks for.
        shrunk = early | {'cases': 1400}
        self.assertEqual(self.compare('repair', shrunk, full, minimums=floor, failed=True)['issues'], [])
        self.assertIn('미확인', str(self.compare('repair', {}, {}, failed=True)['issues']))
        self.assertIn('미확인', str(self.compare('repair', {}, {'collected': 1}, minimums={'collected': 1},
                                               failed=True)['issues']))

    def test_coverage_may_grow_a_check_but_not_trade_one_condition_for_another(self):
        add = dict(add={'refund': [self.CHECK]}, kind='formal')
        more = self.MODEL | dict(states=900, checked_predicates=['NoDoublePay', 'RefundOnce', 'RetryEnds'])
        self.assertEqual(self.compare('coverage', self.MODEL, more, **add)['issues'], [])
        self.assertIn('추가 검사', str(self.compare('coverage', self.MODEL, self.MODEL, **add)['issues']))
        for extra in [dict(depth_limit=30), dict(rejected=20), dict(state_hits={'retried': 9, 'retry': 0})]:
            self.assertIn('추가 검사', str(self.compare('coverage', self.MODEL, self.MODEL | extra, **add)['issues']))
        traded = more | dict(checked_predicates=['NoDoublePay', 'RefundOnce'])
        self.assertIn('RetryEnds', str(self.compare('coverage', self.MODEL, traded, **add)['issues']))
        # Text bounds have no order, so the plan must name the new ones.
        wider = more | dict(bounds='orders 3, requests 3')
        self.assertIn('bounds', str(self.compare('coverage', self.MODEL, wider, **add)['issues']))
        planned = {'bounds': wider['bounds']}
        self.assertEqual(self.compare('coverage', self.MODEL, wider, minimums=planned, **add)['issues'], [])

    def test_final_floor_needs_a_direct_pass_and_every_measurement(self):
        from comparison import minimum_issues
        plan = dict(minimums={self.CHECK: {'cases': 1000, 'class_hits': {'retry': 300}, 'test_ids': ['t.refund'],
                                           'test_class_hits': {'t.refund': {'partial': 80}}}})
        passed, work = {self.CHECK: 'passed'}, {self.CHECK: self.GENERATED}
        self.assertEqual(minimum_issues(plan, work, passed), [])
        self.assertEqual(minimum_issues({}, {}, {}), [])
        for status in ('failed', 'skipped', 'flaky', 'expected_failure'):
            self.assertEqual(len(minimum_issues(plan, work, {self.CHECK: status})), 1)
        self.assertEqual(len(minimum_issues(plan, work, {})), 1)
        self.assertEqual(len(minimum_issues(plan, {}, passed)), 4)
        self.assertIn('class_hits.retry', str(minimum_issues(
            plan, {self.CHECK: self.GENERATED | dict(class_hits={'retry': 299})}, passed)))

    def test_plan_rejects_floors_that_cannot_be_checked(self):
        from comparison import validate_coverage
        validate_coverage(PLAN | dict(minimums={}))
        validate_coverage(PLAN | dict(minimums={LIMIT: {
            'cases': 1, 'state_hits': {'retried': 1}, 'test_class_hits': {'t': {'retry': 1}},
            'checked_predicates': ['Sum'], 'bounds': 'N = 3'}}))
        for minimums in [[], {LIMIT: {}}, {LIMIT: 5}, {'absent::x': {'cases': 1}}, {'Cart.limit': {'cases': 1}},
                         *({LIMIT: limits} for limits in [
                             {'cases': 0}, {'cases': True}, {'cases': '9'}, {'elapsed_ms': 5}, {'class_hits': {}},
                             {'class_hits': {'retry': 0}}, {'class_hits': 3}, {'test_class_hits': {'t': 3}},
                             {'checked_predicates': []}, {'bounds': 3}])]:
            with self.subTest(minimums=minimums), self.assertRaises(ValueError):
                validate_coverage(PLAN | dict(minimums=minimums))

    def test_expected_failure_is_counted_apart_and_blocks_a_verdict(self):
        from presentation import render
        cases = {'Cart.limit': 'passed', 'Cart.duplicate': 'expected_failure'}
        change = dict(id='go', change='faster setup', files=['checks.py'], goal='speed', rounds=3)
        result = evaluate(PLAN, change, [self.batch('before', 100, cases), self.batch('after', 40, cases)] * 3)
        self.assertTrue(result['issues'])
        text = render(dict(change=change, result=result, decision='open', scope='checkout', conditions='fixed cart',
                           reason='waiting', revision='r', base='b', coverage=PLAN['coverage']))
        self.assertIn('| 통과 | 1 | 1 |', text)
        self.assertIn('| 예상된 실패 | 1 | 1 |', text)


if __name__ == '__main__':
    unittest.main()
