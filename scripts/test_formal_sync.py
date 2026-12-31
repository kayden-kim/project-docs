# /// script
# requires-python = ">=3.11"
# ///
"""formal_sync against real temporary Git projects."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().with_name('formal_sync.py')
WORK = SCRIPT.parent.parent / '.work' / 'tmp'
A = '.agents/skills/verify-a/coverage.json'


class SyncTest(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=WORK, prefix='formal-sync-', ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.env = {**os.environ, 'GIT_CEILING_DIRECTORIES': str(self.root.parent),
                    'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}

    def git(self, *args):
        proc = subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args], cwd=self.root,
                              env=self.env, capture_output=True, encoding='utf-8')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def put(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(value, bytes):
            path.write_bytes(value)
        else:
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            path.write_text(text, encoding='utf-8', newline='\n')

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-qm', 'c')
        return self.git('rev-parse', 'HEAD')

    def start(self, files, covers):
        self.git('init', '-q')
        for name, value in files.items():
            self.put(name, value)
        sync = self.commit()
        self.put(A, {'sync_commit': sync, 'covers': covers})
        self.commit()
        return sync

    def run_cli(self, *args, code):
        proc = subprocess.run([sys.executable, '-B', str(SCRIPT), *args], cwd=self.root, env=self.env,
                              capture_output=True, encoding='utf-8')
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc.stdout

    def report(self, code, *args):
        return json.loads(self.run_cli('--json', *args, code=code))

    def skill(self, code, *args):
        skill, = self.report(code, *args)['skills']
        return skill

    def test_unchanged_code_is_clean_and_nothing_is_written(self):
        self.start({'src/a.py': 'def cancel(): pass\n'}, [{'path': 'src/a.py', 'symbols': ['cancel']}])
        index = (self.root / '.git/index').read_bytes()
        marker = (self.root / A).read_bytes()
        objects = sorted((self.root / '.git/objects').rglob('*'))
        os.utime(self.root / 'src/a.py', (1, 1))  # stat-dirty only
        skill = self.skill(0)
        self.assertEqual((skill['status'], skill['mapped'], skill['unmapped']), ('clean', [], []))
        self.assertEqual((self.root / '.git/index').read_bytes(), index)
        self.assertEqual((self.root / A).read_bytes(), marker)
        self.put('src/a.py', 'def cancel(): return 1\n')
        self.skill(1)
        self.assertEqual(sorted((self.root / '.git/objects').rglob('*')), objects)

    def test_every_layer_of_change_and_unicode_paths(self):
        names = ['src/committed.py', 'src/staged.py', 'src/unstaged.py', 'src/reverted.py', '소스/주문 [취소].py']
        self.start({name: f'def f(): return {i}\n' for i, name in enumerate(names)},
                   [{'path': name, 'symbols': ['f'], 'checks': ['Once']} for name in names])
        self.put(names[0], 'def f(): return 10\n')
        self.commit()
        self.put(names[1], 'def f(): return 11\n')
        self.git('add', names[1])
        self.put(names[2], 'def f(): return 12\n')
        self.put(names[3], 'def f(): return 13\n')
        self.git('add', names[3])
        self.put(names[3], 'def f(): return 3\n')  # worktree equals sync, index does not
        self.put(names[4], 'def f(): return 14\n')
        self.put('src/새 호출자.py', 'f()\n')
        self.put('.work/out.txt', 'x')
        self.put('.gitignore', '.work/\n')
        skill = self.skill(1)
        layers = {item['path']: item['layers'] for item in skill['mapped']}
        self.assertEqual(layers, {names[0]: ['committed'], names[1]: ['staged'], names[2]: ['unstaged'],
                                  names[3]: ['staged', 'unstaged'], names[4]: ['unstaged']})
        self.assertEqual([(i['path'], i['change'], i['layers']) for i in skill['unmapped']],
                         [('.gitignore', 'added', ['untracked']), ('src/새 호출자.py', 'added', ['untracked'])])
        self.assertTrue(all(item['checks'] == ['Once'] and not item['stale'] for item in skill['mapped']))
        text = self.run_cli('--skill', 'verify-a', code=1)
        self.assertIn('소스/주문 [취소].py', text)
        self.assertIn('src/새 호출자.py', text)
        self.assertEqual(self.run_cli('--json', code=1), self.run_cli('--json', code=1))

    def test_kept_names_do_not_show_that_the_checked_behavior_is_kept(self):
        source = ('import sqlite3, threading\n'
                  'LOCK = threading.Lock()\n'
                  'STORE = "points.db"\n'
                  'def credit(request):\n'
                  '    with LOCK:\n'
                  '        db = sqlite3.connect(STORE)\n'
                  '        with db:\n'
                  '            db.execute("INSERT INTO applied VALUES (?)", (request,))\n'
                  '            db.execute("UPDATE balance SET points = points + 1")\n')
        names = ['credit', 'LOCK', 'STORE']
        self.start({'credit.py': source},
                   [{'path': 'credit.py', 'symbols': names, 'checks': ['NoLostUpdate']}])
        # Each edit can break a checked rule while every mapped name is still in the file.
        for case, old, new in (
                ('lock no longer taken', 'with LOCK:', 'if True:'),
                ('transaction split in two', '(request,))\n', '(request,))\n            db.commit()\n'),
                ('storage no longer durable', '"points.db"', '":memory:"')):
            with self.subTest(case):
                self.assertEqual(source.count(old), 1)
                self.put('credit.py', source.replace(old, new))
                item, = self.skill(1)['mapped']
                self.assertEqual((item['change'], item['stale'], item['checks']),
                                 ('modified', False, ['NoLostUpdate']))
                self.assertEqual(item['symbols'], [{'name': name, 'state': 'present'} for name in names])

    def test_moves_deletions_and_stale_symbols(self):
        body = ''.join(f'line_{i} = {i}\n' for i in range(20))
        self.start({'committed.py': 'class Order:\n  def cancel(self): pass\n' + body,
                    'moved.py': 'def refund(): pass\n', 'deleted.py': 'def gone(): pass\n',
                    'kept.py': 'def alive(): pass\n', 'edited.rs': 'fn old_name() {}\n'},
                   [{'path': 'committed.py', 'symbols': ['Order.cancel']},
                    {'path': 'moved.py', 'symbols': ['refund']},
                    {'path': 'deleted.py', 'symbols': ['gone']},
                    {'path': 'kept.py', 'symbols': ['alive', 'never', 'aliv']},
                    {'path': 'edited.rs', 'symbols': ['old_name']},
                    {'path': 'never_existed.py', 'symbols': ['x']}])
        self.git('mv', 'committed.py', 'renamed.py')
        self.put('renamed.py', 'class Order:\n  def cancel(self): return 1\n' + body)
        self.commit()
        (self.root / 'moved.py').rename(self.root / 'moved_to.py')  # git never saw this move
        (self.root / 'deleted.py').unlink()
        self.put('edited.rs', 'fn new_name() {}\n')
        skill = self.skill(1)
        found = {item['path']: (item['change'], item.get('new_path'), item['stale'],
                                [s['state'] for s in item['symbols']]) for item in skill['mapped']}
        self.assertEqual(found, {
            'committed.py': ('renamed', 'renamed.py', True, ['present']),
            'moved.py': ('renamed', 'moved_to.py', True, ['present']),
            'deleted.py': ('deleted', None, True, ['removed']),
            'kept.py': (None, None, True, ['present', 'not_found', 'not_found']),
            'edited.rs': ('modified', None, True, ['removed']),
            'never_existed.py': (None, None, True, ['not_found']),
        })
        self.assertEqual(skill['unmapped'], [])

    def test_undeterminable_mappings_are_errors_not_unchanged(self):
        self.start({'src/a.py': 'def f(): pass\n', 'data.bin': b'\0f', '.gitignore': 'ignored.py\n'},
                   [{'path': 'src'}, {'path': 'src/*.py'}, {'path': '../x'}, {'path': 'data.bin', 'symbols': ['f']},
                    {'path': 'ignored.py'}, {'symbols': ['f']}, {'path': 'src/a.py', 'symbols': 'f'}])
        self.put('ignored.py', 'x')
        skill = self.skill(2)
        self.assertEqual(skill['status'], 'error')
        self.assertEqual([item['path'] for item in skill['unsupported']],
                         ['../x', 'covers[5]', 'data.bin', 'ignored.py', 'src', 'src/*.py', 'src/a.py'])

    def test_unchanged_callers_and_observations_follow_only_the_affected_check(self):
        self.start({'policy.py': 'value = 1\n', 'handler.py': 'def cancel(): pass\n',
                    'ledger.py': 'def save(): pass\n', 'other.py': 'cost = 1\n'}, [
            {'path': 'ledger.py', 'role': 'observation', 'symbols': ['save'], 'checks': ['refund']},
            {'path': 'handler.py', 'role': 'caller', 'symbols': ['cancel'], 'checks': ['refund', 'charge']},
            {'path': 'policy.py', 'checks': ['refund']},
            {'path': 'other.py', 'role': 'caller', 'checks': ['charge']}])
        self.assertEqual(self.skill(0)['mapped'], [])
        self.put('policy.py', 'value = 2\n')
        rows = self.skill(1)['mapped']
        self.assertEqual([(row['path'], row.get('role'), row['change']) for row in rows],
                         [('handler.py', 'caller', None), ('ledger.py', 'observation', None),
                          ('policy.py', None, 'modified')])
        self.assertFalse(any(row['stale'] or row['layers'] for row in rows[:2]))
        text = self.run_cli('--skill', 'verify-a', code=1)
        self.assertIn('미변경 호출자 handler.py', text)
        self.assertIn('미변경 최종 관찰 지점 ledger.py', text)
        self.put('policy.py', 'value = 1\n')
        self.put('ledger.py', 'def write(): pass\n')
        caller, observation = self.skill(1)['mapped']
        self.assertEqual((caller['role'], observation['role'], observation['stale']), ('caller', 'observation', True))

    def test_invalid_observation_role_is_not_silently_dropped(self):
        self.start({'a.py': 'value = 1\n'}, [{'path': 'a.py', 'role': 'observaton'}])
        self.assertIn('role', self.skill(2)['unsupported'][0]['reason'])

    def test_bad_markers_do_not_hide_other_skills(self):
        sync = self.start({'a.py': 'x = 1\n'}, [{'path': 'a.py'}])
        other = '.agents/skills/verify-b/coverage.json'
        self.git('branch', 'abcdef0')
        for marker in ('0' * 40, 'HEAD', 'abcdef0', None, sync[:6]):
            with self.subTest(marker=marker):
                self.put(other, {'sync_commit': marker, 'covers': [{'path': 'a.py'}]})
                report = self.report(2)
                self.assertEqual([s['status'] for s in report['skills']], ['clean', 'error'])
                self.assertIn('sync_commit', report['skills'][1]['errors'][0])
        self.put(other, '{')
        self.assertEqual(self.report(2)['skills'][1]['status'], 'error')
        (self.root / other).unlink()
        self.assertIn('coverage.json', self.report(2)['skills'][1]['errors'][0])
        self.assertEqual(self.skill(0, '--skill', 'verify-a')['status'], 'clean')
        self.assertTrue(self.report(2, '--skill', 'verify-none')['errors'])
        self.put(other, {'sync_commit': sync})
        skill = self.skill(2, '--skill', 'verify-b')
        self.assertIn('covers', skill['unsupported'][0]['reason'])

    def test_sync_commit_outside_current_history_is_flagged(self):
        self.start({'a.py': 'x = 1\n'}, [{'path': 'a.py'}])
        self.git('checkout', '-qb', 'side')
        self.put('a.py', 'x = 2\n')
        side = self.commit()
        self.git('checkout', '-q', '-')
        self.put(A, {'sync_commit': side, 'covers': [{'path': 'a.py'}]})
        skill = self.skill(1)
        self.assertEqual(skill['mapped'][0]['change'], 'modified')
        self.assertTrue(skill['warnings'])

    def test_outside_git_is_an_error(self):
        self.assertTrue(self.report(2)['errors'])

    def known_change(self):
        """A reviewed change with a kept symbol, a new caller and an unchanged file; return its case."""
        before = self.start({'.gitignore': '.work/\n', 'src/a.py': 'def cancel(): pass\n',
                             'src/b.py': 'LIMIT = 1\n', 'model.py': 'STATE = 0\n'},
                            [{'path': 'src/a.py', 'symbols': ['cancel']}])
        self.put('src/a.py', 'def cancel(): return 1\n')
        self.put('src/caller.py', 'cancel()\n')
        after = self.commit()
        self.put('.work/sync.json', self.run_cli('--json', '--skill', 'verify-a', code=1))
        # Record paths are relative to the evaluation file, code and model paths to the repository.
        self.put('.work/evidence.md', 'confirmed\n')
        self.put('.work/review.json', {'reviewer': 'r', 'findings': [
            {'id': 'f1', 'code': ['src/a.py'], 'model': ['model.py'], 'claim': 'cancel now returns early'},
            {'id': 'f2', 'code': ['src/a.py'], 'model': [], 'claim': 'lock is no longer held'}]})
        mismatch = lambda name, *paths: {'id': name, 'code': list(paths), 'model': ['model.py']}
        return {'id': 'known', 'skill': 'verify-a', 'before': before, 'after': after,
                'report': 'sync.json', 'review': 'review.json', 'evidence': ['evidence.md'],
                'mismatches': [mismatch('m1', 'src/a.py'), mismatch('m2', 'src/a.py', 'src/b.py'),
                               mismatch('m3', 'src/caller.py')],
                'verdicts': {'f1': 'm1', 'f2': None}}

    def evaluate(self, code, *cases):
        self.put('.work/eval.json', {'version': 1, 'adjudicator': 'owner', 'cases': list(cases)})
        return json.loads(self.run_cli('--evaluate', '.work/eval.json', code=code))

    def test_evaluation_separates_listed_files_from_understood_meaning(self):
        known = self.known_change()
        self.put(A, {'sync_commit': known['after'], 'covers': [{'path': 'src/a.py', 'symbols': ['cancel']}]})
        self.put('src/a.py', 'def cancel(): return 1  # same behavior\n')
        after = self.commit()
        self.put('.work/control.json', self.run_cli('--json', code=1))
        self.put('.work/control-review.json', {'reviewer': 'r', 'findings': [
            {'id': 'f1', 'code': ['src/a.py'], 'model': [], 'claim': 'comment changes the rule'}]})
        control = {**known, 'id': 'control', 'before': known['after'], 'after': after,
                   'report': 'control.json', 'review': 'control-review.json',
                   'mismatches': [], 'verdicts': {'f1': None}}
        index = (self.root / '.git/index').read_bytes()
        result = self.evaluate(1, known, control)
        self.assertEqual(result['status'], 'review')
        summary = result['summary']
        self.assertEqual((summary['cases'], summary['controls'], summary['mismatches']), (2, 1, 3))
        self.assertEqual(summary['candidates'],
                         {'mapped': ['known/m1', 'known/m2'], 'unmapped_only': ['known/m3'],
                          'missed_files': ['known/m2:src/b.py'], 'extra_files': 1})
        self.assertEqual(summary['meaning'],
                         {'found': 1, 'missed': ['known/m2', 'known/m3'], 'findings': 3,
                          'false_positives': ['control/f1', 'known/f2'],
                          'control_false_positives': ['control/f1'],
                          'same_symbol_false_positives': ['control/f1', 'known/f2']})
        self.assertEqual(self.evaluate(1, control, known)['summary'], summary)
        self.assertEqual((self.root / '.git/index').read_bytes(), index)

    def test_evaluation_never_matches_meaning_without_a_verdict(self):
        known = self.known_change()
        # The findings cite the very files of the mismatch, yet were not judged to mean it.
        result = self.evaluate(1, {**known, 'verdicts': {'f1': None, 'f2': None}})
        self.assertEqual(result['summary']['meaning']['missed'], ['known/m1', 'known/m2', 'known/m3'])

    def test_evaluation_reads_preserved_records_outside_the_repository(self):
        known = self.known_change()
        outside = tempfile.TemporaryDirectory(dir=WORK, prefix='formal-sync-records-')
        self.addCleanup(outside.cleanup)
        folder = Path(outside.name)
        for name in ('sync.json', 'review.json', 'evidence.md'):
            (self.root / '.work' / name).rename(folder / name)
        case = {**known, 'mismatches': known['mismatches'][:1], 'verdicts': {'f1': 'm1', 'f2': 'm1'}}
        (folder / 'eval.json').write_text(
            json.dumps({'version': 1, 'adjudicator': 'owner', 'cases': [case]}), encoding='utf-8')
        result = json.loads(self.run_cli('--evaluate', str(folder / 'eval.json'), code=0))
        self.assertEqual((result['status'], result['summary']['meaning']['found']), ('clean', 1))

    def test_repeating_a_case_or_citing_its_findings_cannot_add_evidence(self):
        known = self.known_change()
        duplicate = self.evaluate(2, known, dict(known, id='other'))
        self.assertIn('한 사례', duplicate['errors'][0])
        self.assertIsNone(duplicate['summary'])
        cited = self.evaluate(2, dict(known, evidence=['review.json']))
        self.assertIn('별개', cited['errors'][0])
        self.assertIsNone(cited['summary'])

    def test_evaluation_rejects_answers_not_tied_to_the_recorded_change(self):
        known = self.known_change()
        report = json.loads((self.root / '.work/sync.json').read_text(encoding='utf-8'))
        trimmed = json.loads(json.dumps(report))
        trimmed['skills'][0]['unmapped'] = []
        dirty = json.loads(json.dumps(report))
        dirty['skills'][0]['mapped'][0]['layers'] = ['committed', 'unstaged']
        self.put('.work/trimmed.json', trimmed)
        self.put('.work/dirty.json', dirty)
        for message, change in (
                ('finding ID', {'verdicts': {'f1': 'm1'}}),
                ('mismatch ID', {'verdicts': {'f1': 'm9', 'f2': None}}),
                ('evidence', {'evidence': []}),
                ('파일이 아닙니다', {'evidence': ['none.md']}),
                ('head', {'after': known['before'], 'before': known['after']}),
                ('빠졌습니다', {'report': 'trimmed.json'}),
                ('커밋하지 않은', {'report': 'dirty.json'}),
                ('없는 경로', {'mismatches': [{'id': 'm1', 'code': ['src/typo.py'], 'model': ['model.py']}]}),
                # The model under review is the earlier one; a file added by the change is not it.
                ('없는 경로', {'mismatches': [{'id': 'm1', 'code': ['src/a.py'], 'model': ['src/caller.py']}]}),
                ('바뀐 파일', {'mismatches': [{'id': 'm1', 'code': ['src/b.py'], 'model': ['model.py']}]}),
        ):
            with self.subTest(message):
                result = self.evaluate(2, {**known, **change}, {**known, 'id': 'valid'})
                self.assertIsNone(result['summary'])
                error, = result['errors']
                self.assertIn('known:', error)
                self.assertIn(message, error)


if __name__ == '__main__':
    unittest.main()
