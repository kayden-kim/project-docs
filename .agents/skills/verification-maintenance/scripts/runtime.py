"""Fingerprint one Git work tree, hold its maintenance lock, and run one bounded command."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time


LOCK = '.work/verification-maintenance.lock'
POLL_SECONDS = 0.1
CLEANUP_SECONDS = 10
DISCARD_SECONDS = 2
READ_BYTES = 1 << 18
# Opening a file costs more than hashing it, and both release the interpreter lock.
READ_LANES, PARALLEL_FILES = 4, 32
# A hook or another Git command may export these and silently redirect us to a different repository.
GIT_REDIRECTS = {'GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE', 'GIT_PREFIX'}
BATCH_SYNTAX = frozenset('%!^&|<>"\r\n')
GIT = Path(shutil.which('git') or 'git')
if os.name == 'nt' and GIT.parent.name.lower() == 'cmd':
    # Git for Windows installs a launcher in cmd. Bypass the extra process on every Git call.
    GIT = next((p for arch in ('mingw64', 'clangarm64', 'mingw32')
                if (p := GIT.parent.parent / arch / 'bin/git.exe').is_file()), GIT)


def _spend(stats, **amounts):
    """Add to the caller's counters, when it keeps any."""
    if stats is not None:
        for key, amount in amounts.items():
            stats[key] = round(stats.get(key, 0) + amount, 3)


def _git(root, *args, codes=(0,)):
    env = {key: value for key, value in os.environ.items() if key not in GIT_REDIRECTS}
    result = subprocess.run([GIT, *args], cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    # An unreadable directory is only a warning to Git, but it hides inputs from the listing.
    if result.returncode not in codes or result.stderr:
        detail = result.stderr.decode('utf-8', 'replace').strip()
        raise ValueError(f'Git 작업 트리를 확인할 수 없습니다: {root}: {detail or result.returncode}')
    return result.stdout


def revision(root):
    return _git(root, 'rev-parse', '--verify', '--quiet', 'HEAD', codes=(0, 1)).decode().strip() or 'unborn'


def _folder(path):
    try:
        root = os.path.realpath(path, strict=True)
    except OSError as error:
        raise ValueError(f'저장소 루트를 확인할 수 없습니다: {path}: {error}') from error
    if not os.path.isdir(root):
        raise ValueError(f'저장소 루트는 폴더여야 합니다: {path}')
    return Path(root)


def _head(root):
    """Return the revision, or raise when the folder is not the root of a work tree."""
    output = _git(root, 'rev-parse', '--is-inside-work-tree', '--show-prefix', '--verify', '--quiet', 'HEAD',
                  codes=(0, 1))
    # The blank second line is the empty prefix of a root. An unborn HEAD prints nothing after it.
    match = re.fullmatch(rb'true\n\n(?:([0-9a-f]+)\n)?', output)
    if not match:
        raise ValueError(f'Git 작업 트리의 루트가 아닙니다: {root}')
    return (match[1] or b'unborn').decode('ascii')


def _linked(info):
    """Whether lstat described a symlink or a Windows junction."""
    tag = getattr(info, 'st_reparse_tag', 0)
    return stat.S_ISLNK(info.st_mode) or bool(tag and tag == stat.IO_REPARSE_TAG_MOUNT_POINT)


def _open_regular(path):
    """Open and describe a regular file with one path lookup. Return two Nones for anything else.

    The type and mode come from the descriptor that is read, so a later swap of the path cannot mix two files.
    """
    try:
        descriptor = _open_entry(path)
    except OSError:
        return None, None
    try:
        info = os.fstat(descriptor)
        # Windows opens a link itself here, and fstat does not report it as one.
        if stat.S_ISREG(info.st_mode) and not (
                getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            descriptor, opened = None, descriptor
            return opened, info
    finally:
        if descriptor is not None:
            os.close(descriptor)
    return None, None


def _file_digest(descriptor, before, mode, path):
    digest, size = hashlib.sha256(f'{mode}\0'.encode()), 0
    # Read to the end rather than to the reported size, which is only a hint for the buffer.
    step = min(before.st_size + 1, READ_BYTES)
    while chunk := os.read(descriptor, step):
        digest.update(chunk)
        size += len(chunk)
    after = os.fstat(descriptor)
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(f'읽는 동안 파일이 변경되었습니다: {path}')
    return digest.hexdigest(), size


def _link_digest(root, path, names):
    target = Path(os.path.realpath(path, strict=True))
    relative = target.relative_to(root).as_posix() if target.is_relative_to(root) else ''
    # The target's own entry fingerprints its content, so it must be listed too.
    if relative not in names and not any(name.startswith(f'{relative}/') for name in names):
        raise ValueError(f'링크 대상이 관찰 범위 밖에 있습니다: {path} → {target}')
    return hashlib.sha256(b'120000\0' + json.dumps([os.readlink(path), relative]).encode()).hexdigest()


def _fingerprint(root, path, name, modes, folders):
    """Return an entry's fingerprint and the bytes read, None for a link, or None if the entry is absent.

    `folders` collects the parents already known not to be links during this observation.
    """
    descriptor, info = _open_regular(path)
    try:
        if descriptor is None:
            try:
                info = os.lstat(path)
            except (FileNotFoundError, NotADirectoryError):
                return None
        # Both lookups follow links in every component but the last.
        folder = name.rpartition('/')[0]
        while folder and folder not in folders:
            if _linked(os.lstat(path[:len(path) - len(name) + len(folder)])):
                raise ValueError(f'링크된 폴더를 거치는 입력입니다: {name}')
            folders.add(folder)
            folder = folder.rpartition('/')[0]
        if stat.S_ISLNK(info.st_mode):
            return _link_digest(root, path, modes), None
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f'일반 파일이 아닌 입력입니다: {name}')
        if descriptor is None:
            # An unreadable file fails again here. A Windows cloud placeholder needs this ordinary open.
            descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
            info = os.fstat(descriptor)
        # Windows has no executable bit on disk, and Git may check a symlink out as a plain file.
        # Only the index keeps those modes.
        mode = modes[name] or '100644'
        if os.name != 'nt':
            mode = '100755' if info.st_mode & stat.S_IXUSR else '100644'
        return _file_digest(descriptor, info, mode, path)
    finally:
        if descriptor is not None:
            os.close(descriptor)


def observe(root: Path, stats: dict | None = None) -> tuple[str, dict[str, str]]:
    """Return the revision, as `revision` does, and the fingerprints of `tree` with two Git processes.

    Every call reads every file. Size and times cannot prove that content is unchanged, and a command
    that ran since the last call may have changed anything, so no earlier result is reused.

    `stats` accumulates the cost in place, also when the observation fails: `git_calls`, `git_ms`,
    `hashed_files` and `hashed_bytes` for regular files read, tracked or not, and `hash_ms` for all
    work after Git. Both times are wall time: the Git processes overlap, and so do reads of many files.
    """
    root = _folder(root)
    start = time.perf_counter()
    try:
        # Starting a process is most of the cost of either query, and neither depends on the other's answer.
        with ThreadPoolExecutor(1) as pool:
            # -t puts a tag before every record, so the name of an untracked file cannot pass for an index entry.
            listing = pool.submit(_git, root, 'ls-files', '-t', '-s', '-co', '--exclude-standard', '-z')
            head = _head(root)
            listing = listing.result()
    finally:
        _spend(stats, git_calls=2, git_ms=(time.perf_counter() - start) * 1000)
    start = time.perf_counter()
    modes, result, folders = {}, {}, set()
    hashed_files = hashed_bytes = 0
    prefix = os.path.join(root, '')

    def read(names):
        """Fingerprint one lane up to its first error, which is returned with what was already read."""
        found = {}
        for name in names:
            try:
                if name.endswith('/') or modes[name] == '160000':
                    raise ValueError(f'하위 저장소의 내용은 관찰할 수 없습니다: {name}')
                found[name] = _fingerprint(root, prefix + name, name, modes, folders)
            except OSError as error:
                return found, ValueError(f'입력을 관찰할 수 없습니다: {name}: {error}')
            except ValueError as error:
                return found, error
        return found, None

    try:
        for record in listing.split(b'\0'):
            if record.startswith(b'? '):
                modes[record[2:].decode('utf-8')] = None
            elif record:
                meta, name = record.split(b'\t', 1)
                modes[name.decode('utf-8')] = meta.split(b' ')[1].decode('ascii')

        names = sorted(modes)
        if len(names) < PARALLEL_FILES:
            lanes = [read(names)]
        else:
            with ThreadPoolExecutor(READ_LANES) as pool:
                lanes = list(pool.map(read, (names[lane::READ_LANES] for lane in range(READ_LANES))))
        for found, _ in lanes:
            for name, entry in found.items():
                if entry is None:
                    continue
                result[name], size = entry
                if size is not None:
                    hashed_files += 1
                    hashed_bytes += size
        for _, error in lanes:
            if error:
                raise error
    finally:
        _spend(stats, hashed_files=hashed_files, hashed_bytes=hashed_bytes,
               hash_ms=(time.perf_counter() - start) * 1000)
    return head, result


def tree(root: Path) -> dict[str, str]:
    """Map each present, non-ignored file to SHA-256 over its Git mode, a NUL and its bytes.

    Deleted files have no entry. Anything listed but not observable raises ValueError.
    """
    return observe(root)[1]


if os.name == 'nt':
    import ctypes
    from ctypes import wintypes
    import msvcrt

    CREATE_SUSPENDED = 0x4
    KILL_ON_JOB_CLOSE = 0x2000
    ACCOUNTING_CLASS, LIMITS_CLASS = 1, 9

    class _Limits(ctypes.Structure):
        """JOBOBJECT_EXTENDED_LIMIT_INFORMATION."""
        _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                    ('flags', wintypes.DWORD), ('min_working_set', ctypes.c_size_t),
                    ('max_working_set', ctypes.c_size_t), ('active_limit', wintypes.DWORD),
                    ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD),
                    ('scheduling', wintypes.DWORD), ('io', ctypes.c_ulonglong * 6),
                    ('memory', ctypes.c_size_t * 4)]

    class _Accounting(ctypes.Structure):
        """JOBOBJECT_BASIC_ACCOUNTING_INFORMATION."""
        _fields_ = [('times', ctypes.c_longlong * 4), ('page_faults', wintypes.DWORD),
                    ('total', wintypes.DWORD), ('active', wintypes.DWORD), ('terminated', wintypes.DWORD)]

    _kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    _kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _kernel.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                  wintypes.DWORD, ctypes.c_void_p)
    _kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    _kernel.CreateFileW.restype = wintypes.HANDLE
    _kernel.SetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    INVALID_HANDLE = ctypes.c_void_p(-1).value
    _resume = ctypes.WinDLL('ntdll').NtResumeProcess
    _resume.argtypes = (wintypes.HANDLE,)
    _resume.restype = ctypes.c_long

    def _checked(value):
        if not value:
            raise ctypes.WinError(ctypes.get_last_error())
        return value

    def _open_entry(path):
        """Open for reading without following a link in the last component."""
        # GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE as in open(), OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT.
        handle = _kernel.CreateFileW(path, 0x80000000, 0x3, None, 3, 0x00200000, None)
        if handle == INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_NOINHERIT)
        except OSError:
            _kernel.CloseHandle(handle)
            raise

    def _remove_read_only(path):
        """Delete one file, link or empty folder despite its read-only attribute.

        Clearing the attribute first, as os.chmod does, would also change every other hard link of the file.
        """
        # DELETE, every sharing mode, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT.
        handle = _kernel.CreateFileW(path, 0x10000, 0x7, None, 3, 0x02200000, None)
        if handle == INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            # FileDispositionInfoEx: DELETE | POSIX_SEMANTICS | IGNORE_READONLY_ATTRIBUTE.
            flags = wintypes.DWORD(0x13)
            _checked(_kernel.SetFileInformationByHandle(handle, 21, ctypes.byref(flags), ctypes.sizeof(flags)))
        finally:
            _kernel.CloseHandle(handle)

    def _running(pid):
        # Job handles are not inherited. After a crash Windows terminates the job on close.
        _kernel.OpenProcess.restype = wintypes.HANDLE
        handle = _kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            if ctypes.get_last_error() == 87:  # ERROR_INVALID_PARAMETER: no such process.
                return False
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return _kernel.WaitForSingleObject(wintypes.HANDLE(handle), 0) != 0
        finally:
            _kernel.CloseHandle(handle)

    def _try_lock(descriptor):
        try:
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        except PermissionError:
            return False
        return True

    def _unlock(descriptor):
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)

    def _terminate(job):
        _checked(_kernel.TerminateJobObject(job, 1))
        usage = _Accounting()
        deadline = time.monotonic() + CLEANUP_SECONDS
        while True:
            _checked(_kernel.QueryInformationJobObject(job, ACCOUNTING_CLASS, ctypes.byref(usage),
                                                       ctypes.sizeof(usage), None))
            if not usage.active:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(f'자식 프로세스 {usage.active}개가 종료되지 않았습니다')
            time.sleep(0.01)

    @contextmanager
    def _contained(argv, stopped, **options):
        """Run a command in a job object, so that no descendant outlives the block or this process.

        `stopped` is called once no process of the command is left, and not at all if that is uncertain.
        """
        job = _checked(_kernel.CreateJobObjectW(None, None))
        proc, owned = None, False
        try:
            limits = _Limits(flags=KILL_ON_JOB_CLOSE)
            _checked(_kernel.SetInformationJobObject(job, LIMITS_CLASS, ctypes.byref(limits), ctypes.sizeof(limits)))
            # Suspended until the job owns it: an earlier grandchild would escape.
            proc = subprocess.Popen(argv, creationflags=CREATE_SUSPENDED | subprocess.CREATE_NEW_PROCESS_GROUP,
                                    **options)
            handle = int(proc._handle)
            _checked(_kernel.AssignProcessToJobObject(job, handle))
            owned = True
            if status := _resume(handle):
                raise OSError(f'명령을 시작할 수 없습니다: NTSTATUS {status & 0xFFFFFFFF:#x}')
            yield proc
        finally:
            try:
                if owned:
                    _terminate(job)
                elif proc is not None:
                    proc.kill()
                if proc is not None:
                    proc.wait()
                stopped()
            finally:
                _kernel.CloseHandle(job)
else:
    import fcntl

    def _open_entry(path):
        """Open for reading without following a link in the last component or waiting for a FIFO writer."""
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)

    def _running(pid):
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def _try_lock(descriptor):
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _unlock(descriptor):
        fcntl.flock(descriptor, fcntl.LOCK_UN)

    def _terminate(proc):
        deadline = time.monotonic() + CLEANUP_SECONDS
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            # A container without an init process never reaps zombies, so give up quietly at the deadline.
            while time.monotonic() < deadline:
                os.killpg(proc.pid, signal.SIGKILL)
                time.sleep(0.01)
        except ProcessLookupError:
            proc.wait()

    @contextmanager
    def _contained(argv, stopped, **options):
        """Run a command in its own session and kill what remains of its process group afterwards.

        `stopped` is called after that, and not at all if it fails.
        """
        proc = None
        try:
            proc = subprocess.Popen(argv, start_new_session=True, **options)
            yield proc
        finally:
            if proc is not None:
                _terminate(proc)
            stopped()


@contextmanager
def locked(project: Path):
    """Hold the project's maintenance lock, or raise BlockingIOError at once when it is taken.

    The OS drops the lock when its holder dies. The file stays: removing it would allow two holders.
    """
    root = _folder(project)
    _head(root)
    if not _git(root, 'check-ignore', '--', LOCK, codes=(0, 1)):
        raise ValueError(f'.work/를 Git 제외 대상으로 등록해야 합니다: {root}')
    path = root / LOCK
    path.parent.mkdir(exist_ok=True)
    if _linked(os.lstat(path.parent)) or path.is_symlink():
        raise ValueError(f'잠금 경로에는 링크를 쓸 수 없습니다: {path}')
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        if not _try_lock(descriptor):
            raise BlockingIOError(errno.EWOULDBLOCK, '다른 검증 유지보수 작업이 실행 중입니다', str(path))
        try:
            yield
        finally:
            _unlock(descriptor)
    finally:
        os.close(descriptor)


def _command(argv, cwd, output):
    if (not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv)
            or not argv[0].strip()):
        raise ValueError('명령은 비어 있지 않은 문자열 배열이어야 합니다')
    name, *args = (arg.replace('{result}', str(output)) for arg in argv)
    # Windows would look up a relative program from this process's folder, and never find .cmd launchers.
    found = shutil.which(str(cwd / name) if os.path.dirname(name) else name)
    if found is None:
        raise FileNotFoundError(errno.ENOENT, '실행할 명령을 찾을 수 없습니다', name)
    command = [os.path.abspath(found), *args]
    # Windows runs batch files through cmd.exe, which would interpret these even without shell=True.
    if os.name == 'nt' and found.lower().endswith(('.cmd', '.bat')) and any(
            BATCH_SYNTAX.intersection(arg) for arg in command):
        raise ValueError(f'배치 파일 인수에는 cmd 특수 문자를 쓸 수 없습니다: {name}')
    return command


def busy(project):
    """Probe an existing OS lock without creating a file or mistaking a stale file for an owner."""
    path = project / LOCK
    if path.resolve() != path:
        raise ValueError('잠금 경로가 프로젝트 밖을 가리킵니다.')
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        if not _try_lock(descriptor):
            return True
        _unlock(descriptor)
        return False
    finally:
        os.close(descriptor)


def running(marker):
    if not marker.exists():
        return False
    pid = int(marker.read_text(encoding='ascii'))
    if not 0 < pid <= 0x7fffffff:
        raise ValueError(f'이전 검증 프로세스 종료를 확인할 수 없습니다: {pid}')
    return _running(pid)


def confirm_stopped(marker):
    """Called only under the worktree lock; a dead controller can leave a POSIX group."""
    if running(marker):
        raise ValueError('이전 검증 프로세스 종료를 확인할 수 없습니다.')
    marker.unlink(missing_ok=True)


@contextmanager
def _tracked(command, marker, **options):
    with _contained(command, **options) as proc:
        with marker.open('x', encoding='ascii') as fp:
            fp.write(str(proc.pid))
        yield proc
    # On exceptional exit keep the marker for confirm_stopped under the next worktree lock.
    marker.unlink()


def _identity(info):
    return info.st_dev, info.st_ino


def _discard(path, identity):
    """Delete the temporary folder made for one command, and report `cleanup` and why anything is left.

    Links are removed, not followed. A folder that took the original's place is left alone.
    """
    errors = []

    def failed(function, name, info):
        error = info[1]
        if os.name == 'nt' and function in (os.unlink, os.rmdir) and isinstance(error, PermissionError):
            try:
                return _remove_read_only(name)  # Git writes its objects read-only.
            except OSError as again:
                error = again
        errors.append(error)

    deadline = time.monotonic() + DISCARD_SECONDS
    while True:
        errors.clear()
        try:
            info = os.lstat(path)
            if _linked(info) or not info.st_ino or _identity(info) != identity:
                return {'cleanup': 'retained', 'reason': '실행 전에 만든 임시 폴더와 같은 폴더인지 확인할 수 없습니다'}
            # The replacement, onexc, needs Python 3.12.
            shutil.rmtree(path, onerror=failed)
        except FileNotFoundError:
            return {'cleanup': 'removed'}
        except (OSError, RecursionError) as error:
            errors.append(error)
        if not errors:
            return {'cleanup': 'removed'}
        # Windows may release the files of a terminated process slightly after the process itself.
        if os.name != 'nt' or time.monotonic() >= deadline:
            return {'cleanup': 'retained', 'reason': str(errors[0])}
        time.sleep(0.05)


def execute(argv: list[str], cwd: Path, output: Path, log: Path, timeout: float, stop: Path) -> dict:
    """Run one command until it exits, `stop` appears or `timeout` seconds pass.

    `code` is an int exactly when `interruption` is None. Times cover the command, not the cleanup.

    The folder of `stop` is the run that owns the command, and `output` lies in it. The command gets a new
    temporary folder beside `output`, which is deleted once all its processes have stopped. `temp` names the run,
    the folder relative to it and the `cleanup`: 'removed', or 'retained' with a `reason`. It is None when the
    command was not started. After a crash the folder stays, because nothing proves later who owns it.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout < math.inf:
        raise ValueError('제한 시간은 0보다 큰 유한한 초여야 합니다')
    cwd, output, log, stop = (Path(path).absolute() for path in (cwd, output, log, stop))
    if len({output, log, stop}) != 3:
        raise ValueError('결과·로그·중단 파일의 경로는 서로 달라야 합니다')
    if not output.parent.is_dir():
        raise ValueError(f'결과 폴더가 없습니다: {output.parent}')
    run, parent = (Path(os.path.realpath(path, strict=True)) for path in (stop.parent, output.parent))
    if not output.parent.is_relative_to(stop.parent) or parent != run / output.parent.relative_to(stop.parent):
        raise ValueError(f'결과 폴더는 링크를 거치지 않고 실행 폴더 안에 있어야 합니다: {output.parent}')
    command = _command(argv, cwd, output)
    if os.path.lexists(output):
        raise FileExistsError(errno.EEXIST, '이전 결과를 덮어쓸 수 없습니다', str(output))

    code = interruption = spawn_ms = temp = None
    with log.open('xb') as stream:
        if os.path.lexists(stop):
            interruption = 'stop'
            started, start = datetime.now(timezone.utc), time.perf_counter_ns()
            ended, end = datetime.now(timezone.utc), time.perf_counter_ns()
        else:
            folder = tempfile.mkdtemp(prefix='tmp-', dir=parent)
            identity = _identity(os.lstat(folder))
            temp = {'run': run.name, 'path': Path(folder).relative_to(run).as_posix()}
            # The folder lies in the project's work tree. Without the ceiling, Git started in it would find
            # the project itself, and a test that forgot `git init` would change the user's repository.
            ceilings = filter(None, (str(parent), os.environ.get('GIT_CEILING_DIRECTORIES')))
            env = dict(os.environ, VERIFICATION_RESULT=str(output), TEMP=folder, TMP=folder, TMPDIR=folder,
                       GIT_CEILING_DIRECTORIES=os.pathsep.join(ceilings))
            started, start = datetime.now(timezone.utc), time.perf_counter_ns()
            with _tracked(command, stop.with_name('RUNNING'), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=stream, stderr=subprocess.STDOUT,
                          stopped=lambda: temp.update(_discard(folder, identity))) as proc:
                spawn_ms = round((time.perf_counter_ns() - start) / 1e6, 3)
                while code is None and interruption is None:
                    remaining = timeout - (time.perf_counter_ns() - start) / 1e9
                    if remaining <= 0:
                        interruption = 'timeout'
                    else:
                        try:
                            code = proc.wait(min(POLL_SECONDS, remaining))
                        except subprocess.TimeoutExpired:
                            pass
                    # A stop request wins over an exit or a timeout seen in the same round.
                    if os.path.lexists(stop):
                        code, interruption = None, 'stop'
                ended, end = datetime.now(timezone.utc), time.perf_counter_ns()
    return {'code': code, 'elapsed_ms': max(1, round((end - start) / 1e6)), 'started': started.isoformat(),
            'ended': ended.isoformat(), 'interruption': interruption, 'spawn_ms': spawn_ms, 'temp': temp}
