# /// script
# requires-python = ">=3.11"
# ///
"""Install selected verification tools from one local Git commit, or check a product's pinned copy."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile


LOCK = 'formal-kit.lock.json'
RECIPES = 'formal-kit.just'
INSTALLER = 'scripts/formal_kit.py'
COMMIT = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})')
RUNNER = ('scripts/formal.py', 'scripts/formal_contract.py', 'scripts/formal_workspace.py',
          'docs/templates/formal-manifest.v1.schema.json')
REPORT = ('scripts/docs_check.py', 'scripts/formal_contract.py', 'scripts/formal_coverage.py',
          'scripts/formal_mutations.py', 'scripts/formal_guard.py', 'scripts/formal_workspace.py')
# Features are public recipe names, plus optional adapters and measurement tools.
FEATURES = {
    'formal': RUNNER,
    'properties': RUNNER,
    'properties-extended': RUNNER,
    'formal-manifest': (*RUNNER, 'scripts/formal_manifest.py'),
    'formal-coverage': REPORT,
    'formal-verify': (*RUNNER, *REPORT, 'scripts/formal_verify.py'),
    'formal-impact': (*RUNNER, *REPORT, 'scripts/formal_sync.py', 'scripts/formal_impact.py'),
    'formal-sync': ('scripts/formal_sync.py',),
    'python': (*RUNNER, 'scripts/formal_python.py'),
    'native': (*RUNNER, 'scripts/formal_native.py'),
    'tlc': (*RUNNER, 'tests/native/tlc_check.py'),
    'bench': (*RUNNER, 'scripts/formal_bench.py'),
    'effort': ('scripts/formal_contract.py', 'scripts/formal_effort.py'),
    'history': ('scripts/formal_contract.py', 'scripts/formal_history.py'),
}


def paths(features):
    return {INSTALLER, RECIPES, *(path for name in features for path in FEATURES[name])}


def recipes(justfile, features):
    # Only dependency pins and recipe bodies are shared. Shell, inventory, evidence and verify belong to the product.
    wanted = {'formal-kit-check', *(name for name in features if name.startswith(('formal', 'properties')))}
    lines = justfile.decode().splitlines()
    python, = (line for line in lines if line.startswith('formal_python := '))
    blocks = [python]
    for block in '\n'.join(lines).split('\n\n'):
        match = re.search(r'^([a-z-]+)(?: \*args)?:$', block, re.M)
        if match and match[1] in wanted:
            blocks.append(block)
            wanted.remove(match[1])
    if wanted:
        raise ValueError(f'원본 justfile에 필요한 레시피가 없습니다: {sorted(wanted)}')
    return ('\n\n'.join(blocks) + '\n').encode()


def normalized(content):
    return content.replace(b'\r\n', b'\n')


def bundle(source, commit, features):
    def git(*args):
        proc = subprocess.run(['git', '--no-replace-objects', *args], cwd=source, capture_output=True)
        if proc.returncode:
            raise ValueError(proc.stderr.decode(errors='replace').strip())
        return proc.stdout

    if git('cat-file', '-t', commit).strip() != b'commit':
        raise ValueError('템플릿 원본 커밋을 지정하세요')
    names = sorted((paths(features) - {RECIPES}) | {'justfile'})
    archive = git('archive', '--format=tar', commit, '--', *names)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:') as tree:
        members = {entry.name: entry for entry in tree if entry.isfile()}
        for name in names:
            if name not in members:
                raise ValueError(f'원본 커밋에 일반 파일이 없습니다: {name}')
            files[name] = normalized(tree.extractfile(members[name]).read())
    if files[INSTALLER] != normalized(Path(__file__).read_bytes()):
        raise ValueError('지정한 템플릿 커밋의 formal_kit.py를 사용하세요')
    files[RECIPES] = recipes(files.pop('justfile'), features)
    return files


def hashes(files):
    return {key: hashlib.sha256(data).hexdigest() for key, data in files.items()}


def local(root, name):
    path = root / name
    if path.is_symlink() or path.resolve() != path or (path.exists() and not path.is_file()):
        raise ValueError(f'연결 경로나 일반 파일이 아닌 경로: {name}')
    return normalized(path.read_bytes()) if path.exists() else None


def read_lock(data):
    record = json.loads(data)
    if not isinstance(record, dict) or record.keys() != {'version', 'commit', 'features', 'sha256'} or (
            type(record['version']) is not int or record['version'] != 1):
        raise ValueError(f'{LOCK}: 버전 1의 잠금 형식이 필요합니다')
    commit, features, saved = record['commit'], record['features'], record['sha256']
    if (not isinstance(commit, str) or not COMMIT.fullmatch(commit) or not isinstance(features, list)
            or not features or not all(isinstance(name, str) and name in FEATURES for name in features)
            or features != sorted(set(features))):
        raise ValueError(f'{LOCK}: 커밋 또는 기능 목록 오류')
    if (not isinstance(saved, dict) or saved.keys() != paths(features)
            or not all(isinstance(digest, str) and re.fullmatch('[a-f0-9]{64}', digest) for digest in saved.values())):
        raise ValueError(f'{LOCK}: 필요한 파일 목록 또는 SHA-256 불일치')
    return record


def drift(root, record):
    for name, expected in record['sha256'].items():
        data = local(root, name)
        if data is None:
            yield f'누락: {name}'
        elif hashlib.sha256(data).hexdigest() != expected:
            yield f'수정: {name}'


def check(root, record, args):
    problems = list(drift(root, record))
    if args.commit and record['commit'] != args.commit:
        problems.append(f"커밋 불일치: {record['commit']} != {args.commit}")
    if args.features and sorted(set(args.features)) != record['features']:
        problems.append('채택한 기능 목록과 다릅니다')
    if args.source and not problems:
        original = hashes(bundle(args.source, record['commit'], record['features']))
        problems.extend(f'원본과 다름: {key}' for key, digest in original.items() if digest != record['sha256'][key])
    justfile = local(root, 'justfile') or b''
    if not re.search(rb'''^import +(['"])formal-kit\.just\1[ \t]*$''', justfile, re.M):
        problems.append("제품 justfile에 import 'formal-kit.just'가 필요합니다")
    if problems:
        print('\n'.join(problems), file=sys.stderr)
        return 1
    print(f"공통 검증 도구 일치: {record['commit']} ({len(record['sha256'])}개 파일)")
    return 0


def _cleanup(stage):
    try:
        shutil.rmtree(stage)
    except OSError as error:
        print(f'경고: 임시 폴더 정리 실패: {stage} ({error})', file=sys.stderr)


def _publish(root, pending):
    """Stage the whole revision first; keep the old files until the lock has been published."""
    if not pending:
        return
    stage = Path(tempfile.mkdtemp(dir=root, prefix='.formal-kit-'))
    changed = []
    try:
        for name, content in pending.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            temporary = stage / 'new' / name
            temporary.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_bytes(content)
        for name in pending:
            path, backup = root / name, stage / 'previous' / name
            if path.exists():
                backup.parent.mkdir(parents=True, exist_ok=True)
                path.replace(backup)
            changed.append((path, backup))
            (stage / 'new' / name).replace(path)
    except OSError as error:
        try:
            for path, backup in reversed(changed):
                if backup.exists():
                    backup.replace(path)
                else:
                    path.unlink(missing_ok=True)
        except OSError as recovery:
            raise ValueError(f'설치 실패: {error}. 복구 실패: {recovery}. 이전 파일: {stage / "previous"}') from recovery
        _cleanup(stage)
        raise
    _cleanup(stage)


def install(root, previous, args):
    features = sorted(set(args.features))
    if previous:
        if removed := set(previous['features']) - set(features):
            raise ValueError(f'기존 기능을 생략할 수 없습니다: {sorted(removed)}')
        if changed := list(drift(root, previous)):
            raise ValueError('기존 도구를 복구하거나 변경을 분리하세요:\n' + '\n'.join(changed))
    files = bundle(args.source, args.commit, features)
    managed = previous['sha256'] if previous else {}
    pending = {}
    for name, data in files.items():
        old = local(root, name)
        if old != data:
            if old is not None and name not in managed:
                raise ValueError(f'프로젝트 파일을 덮어쓸 수 없습니다: {name}')
            pending[name] = data
    record = dict(version=1, commit=args.commit, features=features, sha256=hashes(files))
    if record != previous:
        pending[LOCK] = (json.dumps(record, sort_keys=True, indent=2) + '\n').encode()
    _publish(root, pending)
    print(f"공통 검증 도구 설치: {args.commit} · {', '.join(features)}")
    print("제품 justfile에 import 'formal-kit.just'와 프로젝트 변수를 연결하고 just formal-kit-check를 실행하세요.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='action', required=True)
    for action in ('install', 'check'):
        cmd = commands.add_parser(action, allow_abbrev=False)
        installing = action == 'install'
        cmd.add_argument('project', type=Path, **({} if installing else {'nargs': '?', 'default': Path('.')}))
        cmd.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1] if installing else None)
        cmd.add_argument('--commit', required=installing, help='템플릿 전체 커밋 ID')
        cmd.add_argument('--features', nargs='+', choices=sorted(FEATURES), required=installing)
    args = parser.parse_args()
    try:
        if args.commit is not None and not COMMIT.fullmatch(args.commit):
            raise ValueError('전체 커밋 ID가 필요합니다')
        root = args.project.resolve(strict=True)
        data = local(root, LOCK)
        previous = read_lock(data) if data is not None else None
        if args.action == 'install':
            return install(root, previous, args)
        if not previous:
            raise ValueError(f'{LOCK} 누락')
        return check(root, previous, args)
    except (OSError, ValueError, tarfile.TarError) as error:
        print(f'formal-kit: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
