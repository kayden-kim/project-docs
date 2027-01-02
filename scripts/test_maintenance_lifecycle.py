# /// script
# requires-python = ">=3.11"
# ///
"""Exercise safety across command, trial and completed run boundaries in real Git checkouts."""

from contextlib import chdir, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import unittest

sys.dont_write_bytecode = True
import test_verification_maintenance as case
from detection import changes, create, inherited, red_roots
from evidence import read
from report import checkpoint, main
from runtime import locked


class LifecycleTest(unittest.TestCase):
    setUp = case.MaintenanceTest.setUp
    cli = case.MaintenanceTest.cli
    remove_duplicate = case.MaintenanceTest.remove_duplicate

    @property
    def journal(self):
        return self.project / '.work/verification-maintenance/night.json'

    def status(self, key='night'):
        def files():
            # Windows denies even a read of the byte held by the worktree lock.
            return {path: (info.st_mtime_ns, info.st_size, path.read_bytes() if info.st_size and path.is_file() else None)
                    for path in (self.project / '.work').rglob('*') for info in [path.stat()]}
        before = files()
        with chdir(self.project), redirect_stdout(StringIO()) as out:
            self.assertEqual(main([key, '--status', '--json']), 0)
        self.assertEqual(files(), before)
        return json.loads(out.getvalue())

    def test_status_never_creates_a_lock_or_resumes_a_stopped_trial(self):
        self.assertEqual(self.status()['allowed'], ['--start'])
        self.assertFalse((self.project / '.work').exists())
        self.cli('start', case.PLAN)
        self.assertIn('--before', self.status()['allowed'])
        with locked(self.project):
            self.assertEqual(self.status()['allowed'], ['--stop'])
        self.cli('before', case.REDUCE)
        trial = self.status()
        self.assertEqual((trial['phase'], trial['trial']), ('trial', 'before'))
        self.assertIn('--after', trial['allowed'])
        self.assertNotIn('--finish', trial['allowed'])
        self.cli('stop')
        stopped = self.status()
        self.assertEqual(stopped['allowed'], ['--resume', '--close'])
        self.assertEqual(stopped['checks']['evidence'], 'verified')
        self.assertTrue(stopped['manual'])
        user = self.project / 'notes.txt'
        user.write_text('preserve me')
        self.assertEqual(self.status()['allowed'], ['--close'])
        self.cli('resume', expected=2)
        self.assertEqual(user.read_text(), 'preserve me')
        self.cli('close', 'user edit', expected=1)
        self.assertEqual(self.status()['phase'], 'closed')

    def test_completed_status_checks_evidence_and_readiness_without_certifying(self):
        self.cli('start', case.PLAN)
        self.cli('finish')
        ready = self.status()
        self.assertEqual(ready['phase'], 'ready')
        self.assertIn('--review', ready['allowed'])
        self.assertNotIn('--before', ready['allowed'])
        self.assertFalse(read(self.journal)['complete'])
        self.cli('check')
        self.assertEqual(self.status()['phase'], 'complete')
        (self.out / 'summary.md').write_text('different')
        self.assertEqual(self.status()['allowed'], [])
        self.cli('check', expected=2)

    def test_interrupted_checkpoint_restores_pinned_prior_decisions_only(self):
        self.cli('start', case.PLAN)
        self.cli('before', case.REDUCE)
        self.cli('reject', 'retain for now', expected=1)
        state = read(self.journal)
        state['interrupted'] = True
        checkpoint(self.journal, state)
        saved = self.journal.read_bytes()
        self.assertEqual(self.status()['phase'], 'interrupted')
        self.cli('resume')
        self.assertEqual(read(self.journal)['changes'][0]['reason'], 'retain for now')
        self.journal.write_bytes(saved)
        self.change.write_text('{}')
        self.cli('resume', expected=2)
        self.assertEqual(self.status()['phase'], 'damaged')
        self.cli('close', 'damaged', expected=1)
        self.assertEqual(self.journal.read_bytes(), saved)

    def test_completed_comparison_not_overwritten_on_late_tampering(self):
        self.cli('start', case.PLAN)
        self.cli('before', case.REDUCE)
        self.remove_duplicate()
        self.cli('after', self.trial)
        self.cli('accept', case.REVIEW)
        shutil.copyfile(self.trial / 'checks.py', self.project / 'checks.py')
        self.cli('finish')
        path = self.change.with_suffix('.md')
        path.write_text('other owner')
        self.cli('check', expected=2)
        self.assertEqual(path.read_text(), 'other owner')
        self.assertFalse(read(self.journal)['complete'])

    def test_mutator_stops_before_next_command_can_restore_input(self):
        runner = case.RUNNER.replace('import checks', '''from pathlib import Path
import checks
if len(sys.argv) > 2:
    Path('price.py').write_bytes(Path('original').read_bytes())
    Path('.work/second-command').touch()
else:
    Path('price.py').write_text('def charge(*args): return 0')''')
        (self.project / 'original').write_bytes((self.project / 'price.py').read_bytes())
        (self.project / 'run.py').write_text(runner)
        plan = deepcopy(case.PLAN)
        unit = plan['suites']['unit']
        plan['suites']['second'] = dict(unit, command=[*unit['command'], 'restore'])
        self.cli('start', plan)
        self.cli('finish', expected=1)
        self.assertFalse((self.project / '.work/second-command').exists())
        summary = read(self.out / 'summary.json')
        self.assertFalse(summary['ready'])
        self.assertFalse(summary['finals'][0]['runs'][0]['input_verified'])
        self.assertNotEqual((self.project / 'price.py').read_bytes(), (self.project / 'original').read_bytes())

    def test_missing_required_responsibility_blocks_even_after_display_rename(self):
        cmd = case.PLAN['suites']['unit']['command']
        gate = dict(kind='tests', tests=['Cart.limit'], format='junit', command=cmd)
        self.cli('start', case.PLAN | dict(scope_name='Order', required={'release': gate}))
        self.cli('finish')
        self.cli('check')
        self.cli('start', case.PLAN | dict(scope_name='Payment'), run='next')
        self.assertNotIn('--finish', self.status('next')['allowed'])
        self.cli('finish', run='next', expected=1)
        result = read(self.out.parent / 'next/summary.json')
        self.assertFalse(result['ready'])
        self.assertTrue(any(row['id'] == 'release' and row['blocked'] for row in result['summary']['policy_changes']))

    def repair(self):
        (self.project / 'price.py').write_text('def charge(total, amount):\n    return total - amount\n')
        red = self.root / 'red'
        shutil.copytree(self.project, red)
        plan = deepcopy(case.PLAN)
        plan['permissions']['tests'].append('reproduce.py')
        self.cli('start', plan)
        self.cli('before', case.REPAIR)
        self.cli('after', self.trial)
        self.cli('accept', {'floor': dict(case.REVIEW['floor'], tests=[case.LIMIT, case.DUP])})
        return red

    def next_trial(self, red, checks):
        new = self.root / 'next'
        shutil.copytree(self.trial, new)
        for root in (red, new):
            (root / 'checks.py').write_text(checks + '\ndef exact():\n    assert charge(100, 0) == 100\n')
        self.cli('before', dict(id='extra', goal='coverage', change='nonzero charge', files=['checks.py'],
                                add={'floor': ['unit::Cart.exact']}))
        self.cli('after', new, expected=1)
        self.assertIn('night/repair', read(self.out / 'summary.json')['status'])
        return new

    def test_later_trial_must_still_detect_defect_even_with_unchanged_test_names(self):
        red = self.repair()
        new = self.next_trial(red, case.CHECKS.replace('== 0', '<= 0'))
        self.cli('after', new, extra=('--red', str(red)), expected=1)
        row = read(self.out / 'extra/comparison.json')
        self.assertEqual(row['rechecks'][0]['runs'][0]['cases']['Cart.limit'], 'passed')
        self.assertNotIn('--accept', self.status()['allowed'])
        self.assertFalse(read(self.journal)['ready'])

    def test_red_proof_survives_acceptance_but_not_a_changed_historical_reproducer(self):
        red = self.repair()
        new = self.next_trial(red, case.CHECKS)
        self.cli('after', new, extra=('--red', str(red)))
        self.cli('accept', {'floor': dict(case.REVIEW['floor'], tests=[case.LIMIT, case.DUP, 'unit::Cart.exact'])})
        for name in ('price.py', 'checks.py'):
            shutil.copyfile(new / name, self.project / name)
        self.cli('finish')
        self.cli('check')
        self.assertEqual(list(read(self.out / 'summary.json')['summary']['regression_guards']), ['night/repair'])
        plan = read(self.journal)['plan']
        plan['coverage']['floor']['tests'].append('unit::Cart.exact')
        for root in (red, self.project):
            (root / 'reproduce.py').write_text(case.REPRODUCE.replace('!= 0', '> 0'))
        self.cli('start', plan, run='next')
        self.cli('finish', run='next', expected=1)
        self.cli('finish', run='next', extra=('--red', str(red)), expected=1)
        summary = read(self.out.parent / 'next/summary.json')
        self.assertFalse(summary['ready'])
        self.assertEqual(summary['finals'][-1]['rechecks'][0]['replays'][0]['run']['cases']['Cart.limit'], 'passed')

    def test_split_guards_reunite_but_divergent_detection_requires_red(self):
        def source(proofs):
            guard = dict(product='original', paths=['tests/'], impact={}, fingerprints=proofs,
                         witnesses={key: {'test': key} for key in proofs})
            return {'regression_guards': {'night/fix': guard}}

        left, right = source({'a': '1', 'b': '2'}), source({'b': '3', 'c': '4'})
        merged = inherited([left, right])['night/fix']
        self.assertEqual(set(merged['witnesses']), {'a', 'b', 'c'})
        self.assertEqual(merged['fingerprints'], {'a': '1', 'b': None, 'c': '4'})
        self.assertEqual(left['regression_guards']['night/fix']['fingerprints']['b'], '2')

    def test_distinct_red_roots_and_unrelated_suite_do_not_replay_the_wrong_defect(self):
        plan = deepcopy(case.PLAN)
        plan['permissions']['tests'].append('more.py')
        plan['impact'] = {'more.py': ['api']}
        plan['suites']['api'] = dict(plan['suites']['unit'], layer='integration')
        files = {'price.py': 'old', 'cart.json': 'sample', 'reproduce.py': 'r', 'checks.py': 'a', 'more.py': 'b'}
        row = dict(change=case.REPAIR, suites=['unit'], replays=[dict(side='before', test=case.LIMIT,
                   witness=dict(replay=case.REPAIR['replays'][case.LIMIT], input_sha='sample'))])
        state = dict(id='one', plan=plan)
        guard = create(state, row, files, files | {'price.py': 'fixed'})
        state['regression_guards'] = {'one/repair': guard}
        self.assertFalse(list(changes(state, files | {'more.py': 'new'})))
        self.assertEqual(list(next(changes(state, files | {'reproduce.py': 'changed'}))[2]), [case.LIMIT])
        with self.assertRaises(ValueError):
            red_roots(self.project, ['one/repair', 'two/fix'])
        mapping = self.root / 'copies.json'
        mapping.write_text(json.dumps({'one/repair': 'project', 'two/fix': 'trial'}))
        self.assertEqual(red_roots(mapping, ['one/repair', 'two/fix']), {'one/repair': self.project, 'two/fix': self.trial})


if __name__ == '__main__':
    unittest.main()
