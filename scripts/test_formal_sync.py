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


if __name__ == '__main__':
    unittest.main()
