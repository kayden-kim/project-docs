"""One snapshot of the Git work tree: names are listed eagerly, contents are hashed on first access."""

from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from time import perf_counter_ns


def _hash(path):
    digest, size = hashlib.sha256(), 0
    # Most inputs are small: a raw descriptor skips the file object setup, and hashlib.file_digest
    # would zero-fill a 256 KiB buffer per call.
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
    try:
        while chunk := os.read(descriptor, 1 << 16):
            digest.update(chunk)
            size += len(chunk)
    finally:
        os.close(descriptor)
    return digest.hexdigest(), size


def file_hash(path):
    return _hash(path)[0]


def _listing_git():
    """The Git that lists the work tree, without the Git for Windows launcher.

    `cmd\\git.exe` only starts the real Git, so every listing would pay for process start-up twice.
    """
    found = shutil.which('git') if os.name == 'nt' else None
    if found and Path(found).parent.name.lower() == 'cmd':
        for build in ('mingw64', 'clangarm64', 'mingw32'):
            real = Path(found).parents[1] / build / 'bin/git.exe'
            if real.is_file():
                return str(real)
    return 'git'


def ci_identity():
    """Identify one producer attempt independently of the downloaded report and pins."""
    job = os.environ.get('FORMAL_CI_JOB_ID')
    if job is None:
        return None
    if not job or job.strip() != job or not job.isprintable():
        raise ValueError('FORMAL_CI_JOB_ID: 재시도를 구별하는 CI 작업 ID가 필요합니다')
    head = subprocess.run(['git', 'rev-parse', '--verify', 'HEAD^{commit}'], capture_output=True)
    if head.returncode:
        raise ValueError('CI 대상 커밋을 현재 Git 작업 트리에서 확인할 수 없습니다')
    return {'commit': head.stdout.decode('ascii').strip(), 'job_id': job}


class Workspace:
    """Hashes are cached per instance only, so take a new instance to observe later changes.

    A hash reflects the content at first access: read every needed one before running commands.
    """

    def __init__(self):
        start = perf_counter_ns()
        self._root = Path.cwd().resolve()
        listing = subprocess.run([_listing_git(), 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
                                 stdout=subprocess.PIPE)
        if listing.returncode:
            raise ValueError('Git 작업 트리의 입력 목록을 확인하지 못했습니다')
        links = {}  # name -> resolved work-tree target, or False for regular files
        checked_dirs = {}  # directory inside the work tree -> no link or reparse point on its path
        for raw in listing.stdout.split(b'\0'):
            if not raw:
                continue
            name = raw.decode('utf-8')
            # Unmerged index entries repeat a name.
            if name in links or name == '.work' or name.startswith('.work/'):
                continue
            path = os.path.join(self._root, name)
            try:
                mode = os.lstat(path).st_mode
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as error:
                if getattr(error, 'winerror', None) == 123:  # A name Windows cannot check out.
                    continue
                raise
            # lstat follows links and Windows junctions in all but the final component.
            parent = name.rpartition('/')[0]
            if parent and parent not in checked_dirs and not self._check_directory(parent, checked_dirs):
                raise ValueError(f'검증 입력 범위를 확인할 수 없습니다: {name}')
            link = stat.S_ISLNK(mode)
            if link:
                target = Path(path)
                if not target.exists():
                    continue
                resolved = target.resolve(strict=True)
                if not resolved.is_relative_to(self._root) or resolved == self._root:
                    raise ValueError(f'검증 입력 범위를 확인할 수 없습니다: {name}')
                link = resolved.relative_to(self._root).as_posix()
            elif not stat.S_ISREG(mode):
                raise ValueError(f'검증 입력 범위를 확인할 수 없습니다: {name}')
            links[name] = link
        self._links = links
        self._sorted = sorted(links)
        self._hashes = {}  # name -> (fingerprint, bytes read, read ns), in read order
        self.names = links.keys()
        self.bytes_hashed = 0
        # `elapsed_ns` is this listing plus the wall time of every later fingerprint phase.
        self.list_ns = self.elapsed_ns = perf_counter_ns() - start

    def _check_directory(self, path, checked):
        """Record a directory that stays inside the work tree; return False if it leaves."""
        above = path.rpartition('/')[0]
        # An ancestor may leave the work tree and come back, so only the full path below decides.
        if above and above not in checked:
            self._check_directory(above, checked)
        info = os.lstat(os.path.join(self._root, path))
        # Resolving costs far more than lstat and cannot move a chain of plain directories.
        plain = (checked.get(above, not above) and stat.S_ISDIR(info.st_mode)
                 and not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        if not plain and not (self._root / path).resolve(strict=True).is_relative_to(self._root):
            return False
        checked[path] = plain
        return True

    def _fingerprint(self, name):
        start = perf_counter_ns()
        link = self._links[name]
        path = os.path.join(self._root, name)
        if link:
            value, size = hashlib.sha256(json.dumps([os.readlink(path), link]).encode()).hexdigest(), 0
        else:
            value, size = _hash(path)
        return value, size, perf_counter_ns() - start

    def __getitem__(self, name):
        entry = self._hashes.get(name)
        if entry is None:
            entry = self._hashes[name] = self._fingerprint(name)
            self.bytes_hashed += entry[1]
            self.elapsed_ns += entry[2]
        return entry[0]

    def prefetch(self, names):
        """Read just the requested content once. Measure wall time, not summed worker time."""
        start = perf_counter_ns()
        pending = list(dict.fromkeys(name for name in names if name not in self._hashes))
        if len(pending) < 32:
            for name in pending:
                self[name]
            return

        # One job per lane, not one future per file. Workers never mutate the snapshot.
        workers = 4

        def read_lane(first):
            return {pending[index]: self._fingerprint(pending[index]) for index in range(first, len(pending), workers)}

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for entries in pool.map(read_lane, range(workers)):
                self._hashes.update(entries)
                self.bytes_hashed += sum(size for _, size, _ in entries.values())
        self.elapsed_ns += perf_counter_ns() - start

    def reads(self, skip=0):
        """(name, bytes, read ns) of the fingerprints computed after the first `skip`.

        The ns of one file is its own thread's time: concurrent reads overlap, so a sum is not wall time.
        """
        for name, (_, size, ns) in islice(self._hashes.items(), skip, None):
            yield name, size, ns

    def size(self, name):
        """Bytes read for an already fingerprinted name; a link reads none."""
        return self._hashes[name][1]

    def require_link_targets(self, selected):
        # The link identifies the path; the target's own input entry fingerprints its contents.
        for name in selected:
            target = self._links.get(name)
            if not target:
                continue
            paths = [target] if target in self.names else self.under(target)
            if not paths or not selected.issuperset(paths):
                raise ValueError(f'심볼릭 링크 대상도 입력에 등록하세요: {name} → {target}')

    def executable_hash(self, path):
        # Tools must be compared by their bytes, not the name of a symlink.
        if path.is_relative_to(self._root):
            name = path.relative_to(self._root).as_posix()
            if self._links.get(name) is False:
                return self[name]
        return file_hash(path)

    @property
    def hashed(self):
        return len(self._hashes)

    def under(self, path):
        """Names below the directory, sorted."""
        prefix = path.rstrip('/') + '/'
        start = bisect_left(self._sorted, prefix)
        # '0' follows '/', so this bounds exactly the names that start with the prefix.
        return self._sorted[start:bisect_left(self._sorted, prefix[:-1] + '0', start)]
