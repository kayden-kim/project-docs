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

sys.dont_write_bytecode = True  # Checking a product must not leave __pycache__ among its inputs.


LOCK = 'formal-kit.lock.json'
RECIPES = 'formal-kit.just'
INSTALLER = 'scripts/formal_kit.py'
COMMIT = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})')
# The same grammar the formal-verify recipe accepts for formal_evidence.
EVIDENCE = re.compile(r'(?:--(?:guard [A-Za-z0-9_./-]+|(?:scenario|mutation)-target [A-Za-z_][A-Za-z0-9_-]*)(?: |$))*')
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


def dump(justfile):
    """Parse a justfile without evaluating its expressions or running any recipe."""
    proc = subprocess.run(['just', '--justfile', str(justfile), '--dump', '--dump-format', 'json'],
                          capture_output=True)
    if proc.returncode:
        raise ValueError(f'just 설정을 읽을 수 없습니다: {proc.stderr.decode(errors="replace").strip()}')
    return json.loads(proc.stdout)


def walk(recipes, name, order):
    """Record the order in which just first runs each recipe reached through dependencies."""
    if name in order or name not in recipes:
        return
    recipe = recipes[name]
    dependencies = [item['recipe'] for item in recipe['dependencies']]
    for dependency in dependencies[:recipe['priors']]:
        walk(recipes, dependency, order)
    order[name] = len(order)
    for dependency in dependencies[recipe['priors']:]:
        walk(recipes, dependency, order)


def completion_problems(root, features):
    """Compare a formal-verify product's wiring with its rule list. Tool files must already match the lock."""
    from formal_contract import catalog, read

    product = dump(root / 'justfile')
    with tempfile.TemporaryDirectory() as folder:
        alone = Path(folder) / 'justfile'
        alone.write_text("formal_inventory := ''\nformal_evidence := ''\n"
                         f'import {json.dumps((root / RECIPES).as_posix(), ensure_ascii=False)}\n', encoding='utf-8')
        pinned = dump(alone)
    recipes, aliases = product['recipes'], product['aliases']
    values = {name: item['value'] for name, item in product['assignments'].items()}

    # just's allow-duplicate settings let the product silently replace what the import provides.
    problems = [f'공통 레시피를 제품에서 덮어썼습니다: {name}' for name, recipe in pinned['recipes'].items()
                if any(recipes.get(name, {}).get(key) != recipe[key] for key in ('parameters', 'dependencies', 'body'))]
    if values.get('formal_python') != pinned['assignments']['formal_python']['value']:
        problems.append('공통 변수를 제품에서 덮어썼습니다: formal_python')
    order = {}
    walk(recipes, aliases.get('verify', {}).get('target', 'verify'), order)
    if not {'formal-kit-check', 'formal-verify'} <= order.keys() or order['formal-kit-check'] > order['formal-verify']:
        problems.append('verify의 의존 관계에서 formal-kit-check 다음에 formal-verify를 실행해야 합니다')
    if values.get('formal_inventory') != '--require-inventory':
        problems.append("formal_inventory := '--require-inventory'로 고정해야 합니다")

    inventory = root / 'formal-coverage.json'
    if not inventory.is_file():
        return [*problems, 'formal-verify에는 채택한 formal-coverage.json이 필요합니다']
    data = read(inventory)
    _, checks, _ = catalog(data)
    if not any(checks.values()):
        problems.append('규칙 목록에 연결한 필수 검사가 없습니다')
    problems.extend(f'규칙 목록에 {axis} 검사가 있으므로 {axis} 기능을 설치해야 합니다'
                    for axis, ids in checks.items() if ids and axis not in features)

    evidence = values.get('formal_evidence')
    pairs = re.findall(r'--(\S+) (\S+)', evidence) if isinstance(evidence, str) else []
    options = dict(pairs)
    if (not isinstance(evidence, str) or not EVIDENCE.fullmatch(evidence) or len(options) != len(pairs)
            or options.get('guard', '').startswith('-')):
        return [*problems, 'formal_evidence는 --guard, --scenario-target, --mutation-target을 '
                           '한 번씩만 지정하는 문자열로 고정해야 합니다']
    protection = data.get('protection', {})
    required = [name for name, needed in (('guard', any(protection.values())),
                                          ('scenario-target', protection.get('scenarios')),
                                          ('mutation-target', protection.get('mutations'))) if needed]
    problems.extend(f'보호 대상이 있으므로 formal_evidence에 --{name}이 필요합니다'
                    for name in required if name not in options)
    for option, target in options.items():
        if option == 'guard':  # The baseline is provisioned with the evidence, possibly after this check.
            continue
        recipe = recipes.get(aliases.get(target, {}).get('target', target))
        if recipe is None:
            problems.append(f'--{option}: just 타깃이 없습니다: {target}')
            continue
        positional = [item for item in recipe['parameters'] if not item.get('long') and not item.get('short')]
        if not positional or sum(item['default'] is None and item['kind'] != 'star' for item in positional) > 1:
            problems.append(f'--{option}: 결과 경로 인수 하나를 받는 타깃이어야 합니다: {target}')
    return problems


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
    gated = 'formal-verify' in record['features']
    if gated and not problems:
        problems = completion_problems(root, record['features'])
    if problems:
        print('\n'.join(problems), file=sys.stderr)
        return 1
    print(f"공통 검증 도구 일치: {record['commit']} ({len(record['sha256'])}개 파일)")
    print('완료 설정 일치: 검사는 실행하지 않았으며 검증 통과가 아닙니다' if gated
          else 'formal-verify 미채택: 완료 설정은 확인하지 않았습니다')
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
