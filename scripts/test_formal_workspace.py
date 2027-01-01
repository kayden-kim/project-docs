# /// script
# requires-python = ">=3.11"
# ///
"""Exercise lazy work tree snapshots in an isolated Git repository."""

from contextlib import chdir
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
import formal_workspace
from formal_workspace import Workspace, file_hash


def sha(data):
    return hashlib.sha256(data).hexdigest()


def ci_checkout(root, env):
    """Give the isolated CI checkout a real HEAD independent of any receipt."""
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=root, env=env, text=True).strip()

    git('init', '-q')
    commit = git('-c', 'user.name=CI', '-c', 'user.email=ci@example.invalid',
                 'commit-tree', git('write-tree'), '-m', 'verification fixture')
    git('update-ref', 'HEAD', commit)
    env['FORMAL_CI_JOB_ID'] = 'pipeline-42.attempt-2'
    return {'commit': commit, 'job_id': env['FORMAL_CI_JOB_ID']}


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'repo'
        self.root.mkdir()
        # Keep the caller's Git settings, including global ignore files, out of the listing.
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', XDG_CONFIG_HOME=tmp.name)
        isolated = patch.dict(os.environ, env, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        cwd = chdir(self.root)
        cwd.__enter__()
        self.addCleanup(cwd.__exit__, None, None, None)
        self.git('init', '-q')

    def git(self, *args):
        subprocess.run(['git', *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def put(self, name, data=b'x'):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def link(self, name, target, directory=False):
        try:
            os.symlink(target, self.root / name, target_is_directory=directory)
        except OSError as error:
            self.skipTest(f'심볼릭 링크 생성 불가: {error}')

    def test_listing_follows_git_and_work_tree(self):
        self.put('.gitignore', b'*.log\n')
        for name in ('tracked.txt', 'deleted.txt', 'forced.log', '.work/forced', 'gone/file', '한글.txt'):
            self.put(name)
        self.git('add', '-A')
        self.git('add', '-f', 'forced.log', '.work/forced')
        (self.root / 'deleted.txt').unlink()
        (self.root / 'gone/file').unlink()
        (self.root / 'gone').rmdir()
        self.put('gone')  # A parent of a tracked name became a file.
        for name in ('new.txt', 'ignored.log', '.work/report'):
            self.put(name)
        ws = Workspace()
        self.assertEqual(set(ws.names), {'.gitignore', 'tracked.txt', 'forced.log', 'gone', '한글.txt', 'new.txt'})
        self.assertEqual(ws.names - {'.gitignore', 'gone', '한글.txt', 'absent'},
                         {'tracked.txt', 'forced.log', 'new.txt'})
        self.assertNotIn('deleted.txt', ws.names)
        with self.assertRaises(KeyError):
            ws['ignored.log']

    @unittest.skipUnless(os.name == 'nt', 'Git for Windows가 사용자 프로필에서 HOME을 유도합니다')
    def test_listing_keeps_the_users_global_excludes_without_home(self):
        profile = self.root.parent / 'profile'
        profile.mkdir()
        (profile / 'ignore').write_bytes(b'*.secret\n')
        (profile / '.gitconfig').write_text(f'[core]\n\texcludesFile = {(profile / "ignore").as_posix()}\n',
                                            encoding='utf-8')
        self.put('a.secret')
        self.put('a.txt')
        with patch.dict(os.environ, USERPROFILE=str(profile)):
            for name in ('HOME', 'HOMEDRIVE', 'HOMEPATH', 'GIT_CONFIG_GLOBAL'):
                os.environ.pop(name, None)
            self.assertEqual(set(Workspace().names), {'a.txt'})

    def test_hashes_lazily_once(self):
        self.put('a', b'abc')
        self.put('b', b'defgh')
        self.put('empty', b'')
        with patch.object(formal_workspace, '_hash', wraps=formal_workspace._hash) as hashing:
            ws = Workspace()
            self.assertEqual((ws.hashed, ws.bytes_hashed, hashing.call_count), (0, 0, 0))
            listed = ws.elapsed_ns
            self.assertEqual([ws['a'], ws['a'], ws['empty'], ws['empty']],
                             [sha(b'abc'), sha(b'abc'), sha(b''), sha(b'')])
            self.assertEqual(ws.executable_hash(self.root / 'a'), sha(b'abc'))
            self.assertEqual((ws.hashed, ws.bytes_hashed, hashing.call_count), (2, 3, 2))
            self.assertGreaterEqual(ws.elapsed_ns, listed)

    def test_prefetch_matches_lazy_hashes_and_reads_each_file_once(self):
        contents = {f'd/{index}': bytes([index]) * (index * 2100) for index in range(40)}
        for name, data in contents.items():
            self.put(name, data)
        with patch.object(formal_workspace, '_hash', wraps=formal_workspace._hash) as hashing:
            ws = Workspace()
            first = ws['d/3']
            ws.prefetch(set(contents))
            ws.prefetch(['d/0', 'd/1'])
            self.assertEqual({name: ws[name] for name in contents},
                             {name: sha(data) for name, data in contents.items()})
            self.assertEqual(first, sha(contents['d/3']))
            self.assertEqual((ws.hashed, ws.bytes_hashed, hashing.call_count),
                             (len(contents), sum(map(len, contents.values())), len(contents)))
        with self.assertRaises(KeyError):
            ws.prefetch(['d/0', 'absent'])

    def test_a_later_stage_reports_only_its_new_reads(self):
        sizes = {f'd/{index}': index for index in range(40)}
        for name, size in sizes.items():
            self.put(name, b'x' * size)
        with patch.object(formal_workspace, '_hash', wraps=formal_workspace._hash) as hashing:
            ws = Workspace()
            ws['d/3']
            skip = ws.hashed
            ws.prefetch(ws.names)  # 39 pending names take the parallel lanes.
            later = list(ws.reads(skip))
            self.assertEqual(sorted((name, size) for name, size, _ in later),
                             sorted((name, size) for name, size in sizes.items() if name != 'd/3'))
            self.assertEqual(list(ws.reads(ws.hashed)), [])
            self.assertEqual((next(iter(ws.reads()))[0], ws.size('d/3')), ('d/3', 3))
            self.assertEqual(hashing.call_count, len(sizes))

    def test_prefetch_keeps_link_fingerprints(self):
        self.put('target', b'content')
        self.put('other', b'other')
        self.link('file-link', 'target')
        lazy, bulk = Workspace(), Workspace()
        bulk.prefetch(['file-link', 'target', 'other'])
        self.assertEqual([bulk[name] for name in ('file-link', 'target', 'other')],
                         [lazy[name] for name in ('file-link', 'target', 'other')])
        self.assertEqual((bulk.hashed, bulk.bytes_hashed), (3, lazy.bytes_hashed))

    def test_bulk_read_failure_cannot_publish_a_fingerprint_for_a_missing_file(self):
        for i in range(40):
            self.put(f'files/{i}')
        ws = Workspace()
        (self.root / 'files/7').unlink()
        with self.assertRaises(FileNotFoundError):
            ws.prefetch(ws.names)
        self.put('files/7', b'replaced')
        ws.prefetch(ws.names)
        self.assertEqual(ws['files/7'], sha(b'replaced'))
        self.assertEqual((ws.hashed, ws.bytes_hashed), (40, 39 + len(b'replaced')))

    def test_bulk_recheck_detects_same_size_edit_with_restored_timestamp(self):
        for i in range(40):
            self.put(f'inputs/{i}', b'aaa')
        before = Workspace()
        before.prefetch(before.names)
        path = self.root / 'inputs/17'
        info = path.stat()
        path.write_bytes(b'bbb')
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        after = Workspace()
        after.prefetch(after.names)
        self.assertEqual({key for key in after.names if after[key] != before[key]}, {'inputs/17'})

    def test_each_snapshot_rehashes_edit_with_same_size_and_mtime(self):
        path = self.put('a', b'old')
        self.git('add', 'a')
        before = Workspace()
        self.assertEqual(before['a'], sha(b'old'))
        times = path.stat()
        path.write_bytes(b'new')
        os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))
        self.assertEqual(Workspace()['a'], sha(b'new'))
        self.assertEqual(before['a'], sha(b'old'))

    def test_under_stops_at_directory_boundary(self):
        for name in ('src/a', 'src/deep/b', 'src-old/c', 'src.txt', 'src0', 'srcs/d', 'file'):
            self.put(name)
        ws = Workspace()
        for path in ('src', 'src/'):
            self.assertEqual(list(ws.under(path)), ['src/a', 'src/deep/b'])
        self.assertEqual(list(ws.under('src/deep')), ['src/deep/b'])
        for path in ('file', 'sr', 'zzz'):
            self.assertEqual(list(ws.under(path)), [])
        self.assertEqual(ws.hashed, 0)

    def test_paths_stay_bound_to_the_snapshot_directory(self):
        self.put('a', b'here')
        ws = Workspace()
        with chdir(self.root.parent):
            Path('a').write_bytes(b'elsewhere')
            self.assertEqual(ws['a'], sha(b'here'))

    def test_rejects_directory_in_place_of_tracked_file(self):
        self.put('a')
        self.git('add', 'a')
        (self.root / 'a').unlink()
        self.put('a/child')
        with self.assertRaisesRegex(ValueError, '검증 입력 범위.*: a$'):
            Workspace()

    def test_rejects_nested_repository(self):
        self.git('init', '-q', 'nested')
        self.put('nested/a')
        with self.assertRaisesRegex(ValueError, '검증 입력 범위.*: nested'):
            Workspace()

    def test_rejects_directory_outside_git(self):
        with chdir(self.root.parent), self.assertRaisesRegex(ValueError, 'Git 작업 트리'):
            with patch.dict(os.environ, GIT_CEILING_DIRECTORIES=str(self.root.parent.parent)):
                Workspace()

    def test_internal_symlinks_require_target_content_and_skip_dangling_links(self):
        self.put('dir/target', b'content')
        self.link('file-link', os.path.join('dir', 'target'))
        self.link('dir-link', 'dir', directory=True)
        self.link('dangling', 'absent')
        ws = Workspace()
        self.assertEqual(set(ws.names), {'dir/target', 'file-link', 'dir-link'})
        for name in ('file-link', 'dir-link'):
            with self.assertRaisesRegex(ValueError, '링크 대상'):
                ws.require_link_targets({name})
            selected = {name, 'dir/target'}
            ws.require_link_targets(selected)
            before = {key: ws[key] for key in selected}
            self.put('dir/target', b'changed')
            after = Workspace()
            self.assertNotEqual(before, {key: after[key] for key in selected})
            self.put('dir/target', b'content')
        self.put('dir/other')
        with self.assertRaisesRegex(ValueError, '링크 대상'):
            Workspace().require_link_targets({'dir-link', 'dir/target'})

    def test_tracked_file_under_replaced_parent_cannot_leave_workspace(self):
        self.put('.gitignore', b'/folder\n/deep\n')
        for top, replaced in (('folder', 'folder'), ('deep', 'deep/er/nested')):
            with self.subTest(replaced=replaced):
                name = f'{top}/er/nested/tracked.txt'
                self.put(name)
                # A sibling listed first makes the ancestors already checked, plain directories.
                self.put(f'{top}/er/first')
                self.git('add', '-f', name, f'{top}/er/first')
                self.assertIn(name, Workspace().names)
                folder = self.root / replaced
                outside = self.root.parent / f'outside-{top}'
                folder.rename(outside)
                if os.name == 'nt':
                    subprocess.run(['cmd', '/d', '/c', 'mklink', '/J', folder, outside],
                                   check=True, capture_output=True)
                    self.addCleanup(folder.rmdir)
                else:
                    folder.symlink_to(outside, target_is_directory=True)
                with self.assertRaisesRegex(ValueError, f'검증 입력 범위.*{top}/er/'):
                    Workspace()
                self.git('rm', '-q', '--cached', name, f'{top}/er/first')

    def test_rejects_symlink_leaving_the_work_tree(self):
        (self.root.parent / 'outside').write_bytes(b'x')
        self.link('escape', os.path.join('..', 'outside'))
        with self.assertRaisesRegex(ValueError, '검증 입력 범위.*: escape'):
            Workspace()

    def test_file_hash_covers_every_chunk(self):
        data = bytes(range(256)) * 1025
        self.assertEqual(file_hash(self.put('large', data)), sha(data))


if __name__ == '__main__':
    unittest.main()
