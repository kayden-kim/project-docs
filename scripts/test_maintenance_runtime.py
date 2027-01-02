# /// script
# requires-python = ">=3.11"
# ///
"""Exercise work tree fingerprints, the agent lock and bounded commands with real processes."""

from _thread import interrupt_main
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPTS))
from runtime import confirm_stopped, execute, locked, observe, revision, tree


HOLDER = '''import os, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
from runtime import locked
with locked(Path(sys.argv[2])):
    print('held', flush=True)
    sys.stdin.readline()
    os._exit(9)
'''

# Leave what makes a folder hard or dangerous to delete, then report the environment.
LITTER = '''import json, os, stat, subprocess, sys
temp, outside = os.environ['TEMP'], sys.argv[1]
git = subprocess.run(['git', 'rev-parse', '--show-toplevel'], cwd=temp, capture_output=True)
with open(os.environ['VERIFICATION_RESULT'], 'x', encoding='utf-8') as result:
    json.dump([temp, os.environ['TMP'], os.environ['TMPDIR'], os.listdir(temp), git.returncode], result)
os.mkdir(os.path.join(temp, 'objects'))
with open(os.path.join(temp, 'objects', 'blob'), 'w') as blob:
    blob.write('read-only')
os.chmod(blob.name, stat.S_IREAD)
os.link(os.path.join(outside, 'shared'), os.path.join(temp, 'shared'))
if os.name == 'nt':
    import _winapi
    _winapi.CreateJunction(outside, os.path.join(temp, 'link'))
else:
    os.symlink(outside, os.path.join(temp, 'link'))
'''

HOLD = '''import os, sys, time
ready, go = sys.argv[1:]
mine = os.path.join(os.environ['TEMP'], 'mine')
open(mine, 'w').close()
open(ready, 'w').close()
while not os.path.exists(go):
    time.sleep(0.01)
sys.exit(not os.path.exists(mine))
'''

REPLACE = '''import os
temp = os.environ['TEMP']
os.rename(temp, temp + '-moved')
os.mkdir(temp)
open(os.path.join(temp, 'other'), 'w').close()
'''

BEAT = '''import sys, time
for _ in range(1500):
    with open(sys.argv[1], 'a') as beat:
        beat.write('.')
    time.sleep(0.02)
'''

# The grandchild is running before the command exits, asks for a stop or waits to be interrupted.
PARENT = '''import os, subprocess, sys, time
beat, stop, ending, code = sys.argv[1:]
subprocess.Popen([sys.executable, '-c', code, beat])
while not os.path.exists(beat):
    time.sleep(0.01)
if ending == 'stop':
    open(stop, 'w').close()
if ending != 'exit':
    time.sleep(30)
'''

REPORT = '''import json, os, sys
print('first', flush=True)
print('second', file=sys.stderr, flush=True)
with open(os.environ['VERIFICATION_RESULT'], 'x', encoding='utf-8') as result:
    json.dump([os.getcwd(), sys.argv[1:]], result)
sys.exit(3)
'''


class Temporary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def write(self, name, content=''):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
        return path

    def link_folder(self, link, target):
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)


class Repository(Temporary):
    def setUp(self):
        super().setUp()
        subprocess.run(['git', 'init', '-q', self.root], check=True)
        self.write('.gitignore', '.work/\n')

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()


class TreeTest(Repository):
    def test_only_real_input_changes_move_the_fingerprint(self):
        self.write('src/가격.py', 'rate = 1')
        self.write('src/tax.py', 'rate = 1')
        before = tree(self.root)
        self.assertEqual(before.keys(), {'.gitignore', 'src/가격.py', 'src/tax.py'})

        self.write('.work/reports/run.log', 'generated')
        self.assertEqual(tree(self.root), before)

        self.write('src/가격.py', 'rate = 2')
        (self.root / 'src/tax.py').unlink()
        self.write('src/new.py')
        after = tree(self.root)
        self.assertEqual(after.keys(), {'.gitignore', 'src/가격.py', 'src/new.py'})
        self.assertNotEqual(after['src/가격.py'], before['src/가격.py'])
        self.assertEqual(after['.gitignore'], before['.gitignore'])

    def test_replacement_with_equal_size_and_time_is_detected(self):
        path = self.write('rate.py', 'rate = 1')
        info = path.stat()
        before = tree(self.root)
        for replace in (False, True):
            with self.subTest(replace=replace):
                path.write_text('rate = 1', encoding='utf-8')
                target = self.write('.work/rate.py') if replace else path
                target.write_text('rate = 2', encoding='utf-8')
                os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
                if replace:
                    os.replace(target, path)
                after = path.stat()
                self.assertEqual((after.st_size, after.st_mtime_ns), (info.st_size, info.st_mtime_ns))
                self.assertNotEqual(tree(self.root)['rate.py'], before['rate.py'])

    def test_staging_and_committing_move_only_the_revision(self):
        self.write('src/가격.py', 'rate = 1')
        head, files = observe(self.root)
        self.assertEqual((head, files), ('unborn', tree(self.root)))
        self.git('add', 'src')
        self.assertEqual(observe(self.root), (head, files))
        self.git('-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false',
                 'commit', '-qm', 'base')
        self.assertEqual(observe(self.root), (self.git('rev-parse', 'HEAD'), files))
        self.assertEqual(revision(self.root), observe(self.root)[0])

    def test_fingerprint_covers_every_byte(self):
        # Text mode would drop \r and stop at \x1a. The large file needs several reads.
        contents = {'empty': b'', 'small': b'a\r\n\x1a\0b', 'large': b'line\r\n\x1a\0' * 100_000 + b'end'}
        for name, content in contents.items():
            (self.root / name).write_bytes(content)
        files = tree(self.root)
        self.assertEqual({name: files[name] for name in contents},
                         {name: hashlib.sha256(b'100644\0' + content).hexdigest()
                          for name, content in contents.items()})

    def test_cost_accumulates_without_changing_the_observation(self):
        self.write('tracked.py', 'rate = 1')
        self.write('deleted.py', 'gone')
        self.git('add', '.')
        (self.root / 'deleted.py').unlink()
        self.write('src/untracked.py', 'rate = 22')
        self.write('.work/ignored.log', 'not an input')
        size = sum((self.root / name).stat().st_size for name in ('.gitignore', 'tracked.py', 'src/untracked.py'))

        expected = observe(self.root)
        stats = {'snapshots': 7}
        self.assertEqual(observe(self.root, stats), expected)
        first = dict(stats)
        self.assertEqual(observe(self.root, stats=stats), expected)
        self.assertEqual([(seen['hashed_files'], seen['hashed_bytes'], seen['git_calls'], seen['snapshots'])
                          for seen in (first, stats)], [(3, size, 2, 7), (6, 2 * size, 4, 7)])
        for key in ('git_ms', 'hash_ms'):
            self.assertGreater(first[key], 0)
            self.assertGreater(stats[key], first[key])

    def test_failed_observation_still_reports_its_cost(self):
        subprocess.run(['git', 'init', '-q', self.root / 'nested'], check=True)
        stats = {}
        with self.assertRaises(ValueError):
            observe(self.root, stats)
        self.assertEqual((stats['git_calls'], stats['hashed_files']), (2, 1))

    def test_many_files_are_all_read_and_one_failure_rejects_them(self):
        contents = {f'src/{index:03}.py': f'rate = {index}' for index in range(50)}
        for name, content in contents.items():
            self.write(name, content)
        stats = {}
        files = observe(self.root, stats)[1]
        self.assertEqual({name: files[name] for name in contents},
                         {name: hashlib.sha256(b'100644\0' + content.encode()).hexdigest()
                          for name, content in contents.items()})
        self.assertEqual((files.keys(), stats['hashed_files']), (contents.keys() | {'.gitignore'}, 51))
        subprocess.run(['git', 'init', '-q', self.root / 'src/nested'], check=True)
        with self.assertRaises(ValueError):
            observe(self.root)

    def test_change_during_the_read_is_rejected(self):
        path, read = self.write('rate.py', 'rate = 1'), os.read

        def grow(descriptor, size):
            chunk = read(descriptor, size)
            if chunk == b'rate = 1':
                with path.open('ab') as stream:
                    stream.write(b'0')
            return chunk

        with mock.patch.object(os, 'read', grow), self.assertRaises(ValueError):
            tree(self.root)

    def test_unreadable_input_is_not_mistaken_for_a_deleted_one(self):
        path = self.write('secret.txt', 'content')
        if os.name == 'nt':
            import _winapi
            # No sharing: every other open for reading fails until this handle closes.
            handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
            self.addCleanup(_winapi.CloseHandle, handle)
        elif os.geteuid() == 0:
            self.skipTest('root는 권한과 관계없이 파일을 읽습니다')
        else:
            path.chmod(0)
        with self.assertRaises(ValueError):
            tree(self.root)

    def test_input_behind_a_linked_folder_is_rejected(self):
        self.write('src/rate.py', 'rate = 1')
        self.write('other/rate.py', 'rate = 1')
        self.git('add', '.')
        self.assertIn('src/rate.py', tree(self.root))
        source = self.root / 'src'
        (source / 'rate.py').unlink()
        source.rmdir()
        self.link_folder(source, self.root / 'other')
        with self.assertRaises(ValueError):
            tree(self.root)

    @unittest.skipIf(os.name == 'nt', 'Windows 작업 트리에는 FIFO를 만들 수 없습니다')
    def test_fifo_is_rejected_without_waiting_for_a_writer(self):
        path = self.write('pipe', 'regular')
        self.git('add', 'pipe')
        path.unlink()
        os.mkfifo(path)
        with self.assertRaises(ValueError):
            tree(self.root)

    @unittest.skipUnless(os.name == 'nt', 'POSIX에서는 디스크의 권한과 링크를 직접 읽습니다')
    def test_index_only_modes_are_inputs_on_windows(self):
        self.write('tool', 'target')
        self.git('add', 'tool')
        seen = [tree(self.root)['tool']]
        self.git('update-index', '--chmod=+x', 'tool')
        seen.append(tree(self.root)['tool'])
        self.git('update-index', '--cacheinfo', f"120000,{self.git('hash-object', 'tool')},tool")
        seen.append(tree(self.root)['tool'])
        self.assertEqual(len(set(seen)), 3)

    @unittest.skipIf(os.name == 'nt', 'Windows 파일 이름에는 탭과 줄바꿈을 쓸 수 없습니다')
    def test_names_cannot_imitate_git_output(self):
        names = {f"100755 {'0' * 40} 0\ttool", f"H 100755 {'0' * 40} 0\ttool", '? tool', '\nnested/file'}
        for name in names:
            self.write(name)
        self.assertEqual(tree(self.root).keys(), names | {'.gitignore'})
        with self.assertRaises(ValueError):
            tree(self.root / '\nnested')

    @unittest.skipIf(os.name == 'nt', 'Windows 디스크에는 실행 권한 비트가 없습니다')
    def test_executable_bit_is_an_input(self):
        script = self.write('check.sh', '#!/bin/sh\n')
        script.chmod(0o644)
        before = tree(self.root)
        script.chmod(0o755)
        self.assertNotEqual(tree(self.root)['check.sh'], before['check.sh'])

    def test_incomplete_scope_is_rejected(self):
        self.write('nested/inner.py')
        with self.assertRaises(ValueError):
            tree(self.root / 'nested')
        with self.assertRaises(ValueError):
            tree(self.root / 'missing')
        subprocess.run(['git', 'init', '-q', self.root / 'nested'], check=True)
        with self.assertRaises(ValueError):
            tree(self.root)

    def test_link_must_lead_to_an_observed_input(self):
        self.write('real.txt', 'observed')
        self.write('.work/hidden.txt', 'ignored')
        link = self.root / 'link.txt'
        try:
            link.symlink_to('real.txt')
        except OSError as error:
            self.skipTest(f'심볼릭 링크를 만들 수 없습니다: {error}')
        self.assertIn('link.txt', tree(self.root))
        for target in ('.work/hidden.txt', 'missing.txt', SCRIPTS / 'runtime.py'):
            with self.subTest(target=target):
                link.unlink()
                link.symlink_to(target)
                with self.assertRaises(ValueError):
                    tree(self.root)


class LockTest(Repository):
    def test_second_agent_is_refused_until_the_holder_dies(self):
        with subprocess.Popen([sys.executable, '-c', HOLDER, SCRIPTS, self.root], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as holder:
            self.assertEqual(holder.stdout.readline().strip(), 'held')
            with self.assertRaises(BlockingIOError), locked(self.root):
                self.fail('두 작업이 동시에 잠금을 얻었습니다')
            holder.communicate('die\n', timeout=10)
        self.assertEqual(holder.returncode, 9)
        with locked(self.root):
            pass

    def test_failed_work_releases_the_lock(self):
        with self.assertRaisesRegex(RuntimeError, 'broken'), locked(self.root):
            with self.assertRaises(BlockingIOError), locked(self.root):
                self.fail('같은 프로세스가 잠금을 두 번 얻었습니다')
            raise RuntimeError('broken')
        with locked(self.root):
            pass

    def test_unignored_output_folder_is_rejected_untouched(self):
        self.write('.gitignore')
        with self.assertRaises(ValueError), locked(self.root):
            self.fail('제외되지 않은 폴더에 잠금을 만들었습니다')
        self.assertFalse((self.root / '.work').exists())


class ExecuteTest(Temporary):
    def setUp(self):
        super().setUp()
        self.output, self.log, self.stop = (self.root / name for name in ('result.json', 'run.log', 'stop'))

    def run_python(self, code, *args, timeout=30.0):
        return execute([sys.executable, '-c', code, *map(str, args)], self.root, self.output, self.log,
                       timeout, self.stop)

    def test_command_gets_literal_arguments_and_a_fresh_result_path(self):
        literal = '$(exit) %PATH% & "quoted" | *'
        result = self.run_python(REPORT, literal, '--json={result}')
        self.assertGreaterEqual(result['spawn_ms'], 0)
        self.assertLessEqual(result['spawn_ms'], result['elapsed_ms'] + 1)
        self.assertEqual((result['code'], result['interruption']), (3, None))
        self.assertGreater(result['elapsed_ms'], 0)
        started, ended = (datetime.fromisoformat(result[key]) for key in ('started', 'ended'))
        self.assertEqual(started.utcoffset(), timedelta(0))
        self.assertLessEqual(started, ended)
        folder, args = json.loads(self.output.read_text(encoding='utf-8'))
        self.assertTrue(os.path.samefile(folder, self.root))
        self.assertEqual(args, [literal, f'--json={self.output}'])
        self.assertEqual(self.log.read_text().splitlines(), ['first', 'second'])

    def test_previous_evidence_is_never_overwritten(self):
        for path in (self.output, self.log):
            with self.subTest(path=path.name):
                path.write_text('previous', encoding='utf-8')
                with self.assertRaises(FileExistsError):
                    self.run_python('print("new")')
                self.assertEqual(path.read_text(encoding='utf-8'), 'previous')
                path.unlink()
                self.log.unlink(missing_ok=True)

    def test_invalid_limits_and_missing_commands_fail(self):
        for timeout in (0, -1, float('nan'), float('inf'), True):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                self.run_python('pass', timeout=timeout)
        with self.assertRaises(FileNotFoundError):
            execute(['no-such-verification-command'], self.root, self.output, self.log, 1, self.stop)

    @unittest.skipUnless(os.name == 'nt', 'cmd.exe가 배치 파일 인수를 해석하는 Windows 동작')
    def test_batch_launcher_cannot_receive_shell_syntax(self):
        launcher = self.write('launch.cmd', '@echo %*\n')
        with self.assertRaises(ValueError):
            execute([str(launcher), 'a&echo injected'], self.root, self.output, self.log, 10, self.stop)
        result = execute(['./launch.cmd', 'plain'], self.root, self.output, self.log, 10, self.stop)
        self.assertEqual(result['code'], 0)
        self.assertEqual(self.log.read_text().strip(), 'plain')

    def test_recovery_waits_for_orphan_to_exit(self):
        marker = self.root / 'RUNNING'
        with subprocess.Popen([sys.executable, '-c', 'input()'], stdin=subprocess.PIPE,
                              start_new_session=os.name != 'nt') as proc:
            marker.write_text(str(proc.pid))
            with self.assertRaises(ValueError):
                confirm_stopped(marker)
            proc.communicate(b'\n', timeout=5)
        confirm_stopped(marker)
        self.assertFalse(marker.exists())

    def test_existing_stop_prevents_the_start(self):
        self.stop.touch()
        result = self.run_python('open("started", "w").close()')
        self.assertEqual((result['code'], result['interruption'], result['temp']), (None, 'stop', None))
        self.assertGreater(result['elapsed_ms'], 0)
        self.assertFalse((self.root / 'started').exists())

    def test_timeout_interrupts_the_command(self):
        result = self.run_python('import time; time.sleep(30)', timeout=0.3)
        self.assertEqual((result['code'], result['interruption']), (None, 'timeout'))
        self.assertGreaterEqual(result['elapsed_ms'], 300)
        self.assertLess(result['elapsed_ms'], 10_000)

    def test_temporary_folder_is_private_and_deleted_without_following_links(self):
        subprocess.run(['git', 'init', '-q', self.root], check=True)
        shared = self.write('outside/shared', 'shared')
        shared.chmod(stat.S_IREAD)
        self.addCleanup(shared.chmod, stat.S_IREAD | stat.S_IWRITE)
        sentinel = self.write('tmp-other/keep', 'of another command')
        result = self.run_python(LITTER, shared.parent)
        self.assertEqual(result['code'], 0, self.log.read_text(encoding='utf-8', errors='replace'))

        temp, *others, entries, git = json.loads(self.output.read_text(encoding='utf-8'))
        folder = Path(temp)
        self.assertEqual((others, entries, folder.parent), ([temp, temp], [], self.root))
        self.assertNotEqual(git, 0, '임시 폴더에서 프로젝트 저장소를 찾았습니다')
        self.assertEqual(result['temp'], {'run': self.root.name, 'path': folder.name, 'cleanup': 'removed'})
        self.assertFalse(os.path.lexists(folder))
        self.assertEqual(shared.read_text(), 'shared')
        self.assertFalse(shared.stat().st_mode & stat.S_IWRITE)
        self.assertEqual(sentinel.read_text(), 'of another command')

    def test_refused_command_leaves_the_running_one_its_temporary_folder(self):
        ready, go = self.root / 'ready', self.root / 'go'
        results = []
        first = Thread(target=lambda: results.append(self.run_python(HOLD, ready, go)))
        first.start()
        try:
            deadline = time.monotonic() + 20
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            with self.assertRaises(FileExistsError):
                execute([sys.executable, '-c', 'pass'], self.root, self.root / 'second.json',
                        self.root / 'second.log', 30, self.stop)
            self.assertEqual(len(list(self.root.glob('tmp-*'))), 1)
        finally:
            go.touch()
            first.join()
        self.assertEqual((results[0]['code'], results[0]['temp']['cleanup']), (0, 'removed'))

    def test_folder_that_replaced_the_temporary_one_is_kept(self):
        result = self.run_python(REPLACE)
        self.assertEqual((result['code'], result['temp']['cleanup']), (0, 'retained'))
        self.assertTrue(result['temp']['reason'])
        self.assertTrue((self.root / result['temp']['path'] / 'other').exists())

    def test_result_folder_outside_the_run_is_refused(self):
        outside, run = self.root / 'outside', self.root / 'run'
        outside.mkdir()
        run.mkdir()
        self.link_folder(run / 'linked', outside)
        for folder in (outside, run / 'linked'):
            with self.subTest(folder=folder.name), self.assertRaises(ValueError):
                execute([sys.executable, '-c', 'pass'], self.root, folder / 'result', folder / 'log', 30, run / 'STOP')
        self.assertEqual(list(outside.iterdir()), [])

    def test_no_descendant_survives_any_ending(self):
        def interrupt(beat):
            deadline = time.monotonic() + 20
            while not beat.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            interrupt_main()

        for ending, expected in [('exit', (0, None)), ('stop', (None, 'stop')), ('interrupt', None)]:
            with self.subTest(ending=ending):
                beat = self.root / f'{ending}.beat'
                self.log = self.root / f'{ending}.log'
                args = PARENT, beat, self.stop, ending, BEAT
                if expected is None:
                    thread = Thread(target=interrupt, args=(beat,))
                    with self.assertRaises(KeyboardInterrupt):
                        thread.start()
                        self.run_python(*args)
                    thread.join()
                else:
                    result = self.run_python(*args)
                    self.assertEqual((result['code'], result['interruption']), expected)
                size = beat.stat().st_size
                time.sleep(0.3)
                self.assertEqual(beat.stat().st_size, size)
                self.assertEqual(list(self.root.glob('tmp-*')), [])
                self.stop.unlink(missing_ok=True)


if __name__ == '__main__':
    unittest.main()
