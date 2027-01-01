# /// script
# requires-python = ">=3.11"
# ///
"""Install selected verification tools from one local Git commit, check a product's pinned copy, or diagnose its setup."""

import argparse
import hashlib
import io
import json
import os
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
INVENTORY = 'formal-coverage.json'
IMPORT = re.compile(rb'''^import +(['"])formal-kit\.just\1[ \t]*$''', re.M)
IMPORT_PROBLEM = "제품 justfile에 import 'formal-kit.just'가 필요합니다"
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
    'formal-sync': ('scripts/formal_contract.py', 'scripts/formal_sync.py'),
    'python': (*RUNNER, 'scripts/formal_python.py'),
    'native': (*RUNNER, 'scripts/formal_native.py'),
    'tlc': (*RUNNER, 'tests/native/tlc_check.py'),
    'bench': (*RUNNER, 'scripts/formal_bench.py'),
    'effort': ('scripts/formal_contract.py', 'scripts/formal_effort.py'),
    'history': ('scripts/formal_contract.py', 'scripts/formal_history.py'),
    'ci-record': ('scripts/formal_ci.py',),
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
        # The public recipe's header may name dependencies; its private helper shares the block.
        match = re.search(r'^([a-z-]+)(?: \*args)?:(?: .*)?$', block, re.M)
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


def read_lock(data, *, installing=False):
    record = json.loads(data)
    if not isinstance(record, dict) or record.keys() != {'version', 'commit', 'features', 'sha256'} or (
            type(record['version']) is not int or record['version'] != 1):
        raise ValueError(f'{LOCK}: 버전 1의 잠금 형식이 필요합니다')
    commit, features, saved = record['commit'], record['features'], record['sha256']
    if (not isinstance(commit, str) or not COMMIT.fullmatch(commit) or not isinstance(features, list)
            or not features or not all(isinstance(name, str) and name in FEATURES for name in features)
            or features != sorted(set(features))):
        raise ValueError(f'{LOCK}: 커밋 또는 기능 목록 오류')
    expected = paths(features)
    # A sync-only installation previously shipped without the shared contract. Only an upgrade
    # can extend that complete old file set; checks and diagnostics require the current set.
    if installing and features == ['formal-sync'] and isinstance(saved, dict) and 'scripts/formal_contract.py' not in saved:
        expected.remove('scripts/formal_contract.py')
    if (not isinstance(saved, dict) or saved.keys() != expected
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


def imports_kit(root):
    return bool(IMPORT.search(local(root, 'justfile') or b''))


def adopted_inventory(root):
    """Parse policy once, keeping the exact inventory identity for read-only diagnosis."""
    path = root / INVENTORY
    if not path.is_file():
        return None
    from formal_contract import catalog, read_inventory
    data, digest = read_inventory(path)
    groups, checks, contracts = catalog(data)
    return data, checks, groups, contracts, digest


def axis_features(checks):
    """A verification axis with required checks needs the feature of the same name."""
    return {axis for axis, ids in checks.items() if ids}


def producer_options(protection):
    """Evidence producers that formal_evidence must name for the protected targets."""
    return [option for option, key in (('scenario-target', 'scenarios'), ('mutation-target', 'mutations'))
            if protection.get(key)]


def completion_problems(root, features, adopted):
    """Compare a formal-verify product's wiring with its rule list. Tool files must already match the lock."""
    from formal_contract import serial_checks
    from formal_guard import completion_pin, parse_evidence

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

    if not adopted:
        return [*problems, f'formal-verify에는 채택한 {INVENTORY}이 필요합니다']
    data, checks = adopted[:2]
    if not any(checks.values()):
        problems.append('규칙 목록에 연결한 필수 검사가 없습니다')
    problems.extend(f'규칙 목록에 {axis} 검사가 있으므로 {axis} 기능을 설치해야 합니다'
                    for axis in sorted(axis_features(checks) - set(features)))

    evidence = values.get('formal_evidence')
    try:
        # Expressions and backticks are dumped unevaluated, so only a constant string can be checked.
        if not isinstance(evidence, str):
            raise ValueError('상수 문자열이 아닙니다')
        options = parse_evidence(evidence)
        serial_checks(options.serial, checks)
    except ValueError as error:
        return [*problems, f'formal_evidence: {error}']
    protection = data.get('protection', {})
    try:
        completion_pin(protection, options.guard)
    except ValueError as error:
        problems.append(f'formal_evidence: {error}')
    targets = {'scenario-target': options.scenario_target, 'mutation-target': options.mutation_target}
    problems.extend(f'보호 대상이 있으므로 formal_evidence에 --{name}이 필요합니다'
                    for name in producer_options(protection) if targets[name] is None)
    for option, target in targets.items():
        if target is None:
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
    if not imports_kit(root):
        problems.append(IMPORT_PROBLEM)
    gated = 'formal-verify' in record['features']
    if gated and not problems:
        problems = completion_problems(root, record['features'], adopted_inventory(root))
    if problems:
        print('\n'.join(problems), file=sys.stderr)
        return 1
    print(f"공통 검증 도구 일치: {record['commit']} ({len(record['sha256'])}개 파일)")
    print('완료 설정 일치: 검사는 실행하지 않았으며 검증 통과가 아닙니다' if gated
          else 'formal-verify 미채택: 완료 설정은 확인하지 않았습니다')
    return 0


def setup_lines(data):
    """Example product wiring for the adopted list. Placeholders are the product's choices, never approvals."""
    from formal_guard import completion_pin

    protection = data.get('protection', {})
    options = []
    try:
        completion_pin(protection, None)
    except ValueError:  # Protection, or a pin from the trusted job, requires a baseline.
        options.append('--guard <이전 채택 보고서 경로>')
    guarded = bool(options)
    labels = {'scenario-target': '일반 시험', 'mutation-target': '결함 주입'}
    producers = producer_options(protection)
    options.extend(f'--{name} <{labels[name]} 타깃>' for name in producers)
    lines = ['제품 justfile 예시 (기존 verify의 필수 검사는 유지):',
             "  formal_inventory := '--require-inventory'",
             f"  formal_evidence := '{' '.join(options)}'",
             "  import 'formal-kit.just'",
             '',
             '  verify: formal-kit-check formal-verify']
    if producers:
        lines.append('결과 생성 타깃은 제품이 만듭니다. just <타깃> <출력 경로>가 이번 결과를 새 파일에 써야 합니다.')
    if guarded:
        lines.append('FORMAL_GUARD_SHA256은 변경 측이 수정할 수 없는 CI 설정에서 공급합니다. '
                     '진단은 지문을 계산하거나 기준을 승인하지 않습니다.')
    else:
        lines.append('보호 대상이 없어 보호 기준과 결과 생성 타깃은 필요하지 않습니다. 고위험 규칙에만 선택합니다.')
    return lines


def _saved_summary(root, data, digest):
    """Return (report, None) only for the summary of this exact rule list, otherwise (None, why not)."""
    from formal_contract import read
    source = root / '.work/reports/formal-coverage/summary.json'
    if not source.is_file():
        return None, '집계 보고서 없음'
    try:
        report = read(source)
    except (OSError, ValueError) as error:
        return None, f'보고서를 읽을 수 없음 ({error})'
    if (not isinstance(report, dict) or report.get('inventory_hash') != digest
            or report.get('revision') != data['revision']):
        return None, '현재 규칙 목록과 일치하는 보고서 없음'
    return report, None


def _observed(report):
    """What the summary's own runs reported per check. A missing or malformed field offers no candidate."""
    def names(value):
        return sorted(value) if isinstance(value, list) and all(isinstance(name, str) for name in value) else []

    def keys(value):
        return sorted(value) if isinstance(value, dict) else []

    found = {}
    for axis in (report, report.get('properties')):
        results = axis.get('results') if isinstance(axis, dict) else None
        if not isinstance(results, dict):
            continue
        for check, item in results.items():
            run = item.get('run') if isinstance(item, dict) else None
            if not isinstance(run, dict) or run.get('origin') not in ('executed', 'reused'):
                continue  # Results carried over from an earlier selection describe older inputs.
            workload = run.get('workload') if isinstance(run.get('workload'), dict) else {}
            per_test = workload.get('test_class_hits')
            count, duration = item.get('collected'), run.get('duration_ms')
            found[check] = {
                'tests': names(item.get('test_ids')) or keys(workload.get('test_cases')),
                'collected': count if type(count) is int else 0,
                'predicates': names(workload.get('checked_predicates')),
                'classes': keys(workload.get('class_hits')),
                'test_classes': {test: keys(value) for test, value in per_test.items()}
                if isinstance(per_test, dict) else {},
                'duration_ms': duration if type(duration) in (int, float) else None}
    return found


def _some(values):
    return ', '.join(values[:5]) + (f' 외 {len(values) - 5}개' if len(values) > 5 else '')


def _candidate_lines(data, groups, observed):
    """Opt-in protection work in priority order. Names are for review; nothing is adopted or ranked by risk."""
    protected = set(data.get('protection', {}).get('rules', []))
    links, unmapped = {}, {}
    for axis, label in (('formal', '설계'), ('properties', '구현')):
        for rows in groups[axis].values():
            for key, row in rows.items():
                rule = key.partition('/')[0]
                for check in row.get('checks', ()):
                    links.setdefault(check, []).append((rule, row))
                if row['coverage'] in ('none', 'unclassified'):
                    unmapped.setdefault(rule, []).append(f"{label} {key}({row['coverage']})")

    proofs, wide, floors = [], [], []
    for check, policy in sorted(data['check_policy'].items()):
        kind, seen = policy['kind'], observed.get(check, {})
        predicate = kind in ('model', 'proof')
        field, unit = ('required_predicates', '명제') if predicate else ('test_ids', '시험')
        declared = policy.get(field, [])
        known = declared or seen.get('predicates' if predicate else 'tests', [])
        if kind == 'proof' and not declared:
            proofs.append(check + (f' · 보고된 명제: {_some(known)}' if known else ''))

        count = len(known) or (0 if predicate else seen.get('collected', 0))
        rules = sorted({rule for rule, _ in links[check]})
        if len(rules) > 1 or count > 1:
            duration = seen.get('duration_ms')
            actions = []
            if not declared:
                actions.append(f'{field} 지정' + (f' (보고된 ID: {_some(known)})' if known else ''))
            if len(declared) != 1 and any(rule not in protected or check not in row.get('bindings', {})
                                          for rule, row in links[check]):
                actions.append('보호하려면 규칙·경계조건별 bindings 지정')
            if duration is not None:
                actions.append('실행 비용이 크면 명령 분할 검토')
            if blocked := [gap for rule in rules if rule not in protected for gap in unmapped.get(rule, ())]:
                actions.append(f'보호 전 대응 필요: {_some(blocked)}')
            if actions:
                size = f'규칙 {len(rules)}개' + (f' · {unit} {count}개' if count else '')
                cost = '' if duration is None else f' · {duration / 1000:.1f}s'
                wide.append((-(duration or 0), -len(rules), -count, check,
                             f"{check} ({kind}) · {size}{cost}: {'; '.join(actions)}"))

        if kind == 'generated':
            per_test = policy.get('required_test_classes', {})
            # A check-wide floor already pins the only test of a single-test command.
            if len(known) <= 1 and 'required_classes' in policy:
                continue
            if missing := [test for test in known if test not in per_test]:
                details = []
                for test in missing[:5]:
                    classes = seen.get('test_classes', {}).get(test)
                    details.append(f'{test} [보고된 분류: {_some(classes)}]' if classes else test)
                extra = f' 외 {len(missing) - 5}개' if len(missing) > 5 else ''
                floors.append(f"{check}: required_test_classes 없는 시험 {', '.join(details)}{extra}")
            elif not known and not per_test:
                classes = seen.get('classes')
                floors.append(f'{check}: 분류 하한 없음' + (f' (보고된 분류: {_some(classes)})' if classes else ''))

    guard = [gap for rule in sorted(protected) for gap in unmapped.get(rule, ())]
    sections = (('required_predicates 없는 증명 (보호 여부와 관계없이 통과할 수 없음)', proofs),
                ('보호 규칙의 대응 없는 행 (보호 기준 대조에서 실패)', guard),
                ('여러 규칙·시험을 묶은 명령 (실행 시간이 긴 순)', [entry[-1] for entry in sorted(wide)]),
                ('도달 분류 하한이 없는 생성 검사', floors))
    if not any(entries for _, entries in sections):
        return
    yield '보호 정책 후보 (우선순위순. 채택은 선택이며 규칙 목록을 바꾸지 않음, 위험도는 업무 규칙별로 판단):'
    for priority, (title, entries) in enumerate(sections, 1):
        if entries:
            yield f'  {priority}. {title}: {len(entries)}개'
            yield from (f'     - {entry}' for entry in entries[:5])
            if len(entries) > 5:
                yield f'     - 외 {len(entries) - 5}개'


def _adoption_lines(root, adopted):
    """Inspect scope even without a runner installation. A saved summary is never a fresh verdict."""
    data, checks, groups, contracts, digest = adopted
    protection = data.get('protection', {})
    yield f"규칙 목록: 설계 검사 {len(checks['formal'])}개, 구현 검사 {len(checks['properties'])}개"
    yield (f"보호: 규칙 {len(protection.get('rules', []))}개 · 시나리오 {len(protection.get('scenarios', []))}개 · "
           f"필수 변형 {len(protection.get('mutations', []))}개 · 하한 지정 검사 {len(data.get('minimums', {}))}개")
    for axis, label in (('formal', '설계'), ('properties', '구현')):
        for group, title in (('rules', '규칙'), ('boundaries', '경계조건')):
            rows = groups[axis][group]
            if not rows:
                continue
            gaps = [key for key, row in rows.items() if row['coverage'] in ('none', 'unclassified')]
            unknown = sum(rows[key]['coverage'] == 'unclassified' for key in gaps)
            examples = f" ({', '.join(gaps[:5])})" if gaps else ''
            yield f"{label} {title}: 미분류 {unknown}개 · 대응 없음 {len(gaps) - unknown}개{examples}"
    for kind, field in (('model', 'required_predicates'), ('proof', 'required_predicates'),
                        ('test', 'test_ids'), ('generated', 'test_ids'), ('generated', 'required_test_classes')):
        policies = [entry for entry in data['check_policy'].values() if entry['kind'] == kind]
        if policies:
            count = sum(field in entry for entry in policies)
            yield f"정책: {kind} · {field} 지정 {count}/{len(policies)}개"
    gaps = []
    for check, contract in contracts.items():
        if unbound := contract.get('unbound'):
            policy = contract['policy']
            field = 'required_predicates' if policy['kind'] in ('model', 'proof') else 'test_ids'
            missing = 'bindings' if policy.get(field) else field
            gaps.append(f"{check} · {missing} 누락 ({', '.join(unbound[:5])})")
    if gaps:
        yield f"보호 근거 부족 {len(gaps)}개 검사 (최대 5개 표시):"
        yield from gaps[:5]

    report, unavailable = _saved_summary(root, data, digest)
    yield from _candidate_lines(data, groups, _observed(report) if report else {})
    if unavailable:
        yield f'실행 근거: {unavailable}'
        return
    yield '저장된 보고서 기준 (현재 코드·로그는 재검증하지 않음):'
    for scope, label, axis in (('formal', '설계', report), ('properties', '구현', report.get('properties'))):
        for group, title in (('rules', '규칙'), ('boundaries', '경계조건')):
            rows = axis.get(group) if isinstance(axis, dict) else None
            missing = [key for key, row in groups[scope][group].items() if row.get('checks')
                       and not (isinstance(rows, dict) and isinstance(rows.get(key), dict)
                                and rows[key].get('status') == 'passed')]
            if missing:
                yield f"  {label} {title} 통과 근거 없음 {len(missing)}개 ({', '.join(missing[:5])})"
    execution = report.get('scenario_execution')
    if (isinstance(execution, dict) and isinstance(execution.get('linked_without_checks'), list)
            and isinstance(execution.get('tests'), dict)):
        yield (f"  규칙만 연결 {len(execution['linked_without_checks'])}개 · "
               f"일반 시험 미제출 {execution['tests'].get('not_reported', 0)}개")
    else:
        yield '  시나리오 실행 집계 없음'


def diagnose(root, record):
    """Report what the product still needs. Reads only: no install, no product checks, no approval."""
    adopted = adopted_inventory(root)
    locked = set(record['features']) if record else set()
    required, problems = set(), []
    intact = gated = False
    if record:
        problems = list(drift(root, record))
        intact = not problems
        if not imports_kit(root):
            problems.append(IMPORT_PROBLEM)
        gated = 'formal-verify' in locked and not problems
        if gated:
            problems = completion_problems(root, record['features'], adopted)
    elif (root / RECIPES).exists() or imports_kit(root):
        problems.append(f'{LOCK} 없이 {RECIPES} 또는 import가 있습니다. 설치 전이면 설치하고, '
                        '설치했던 제품이면 채택 커밋의 파일과 잠금을 함께 복구하세요')
    traces = bool(problems)

    if adopted:
        data, checks = adopted[:2]
        if any(checks.values()):
            required = {'formal-verify', *axis_features(checks)}
            # An existing adapter beside a lock is the product's copy; only a missing one blocks the checks.
            if (any('native_inputs' in policy for policy in data['check_policy'].values())
                    and not (record and (root / 'scripts/formal_native.py').is_file())):
                required.add('native')
        elif not gated:
            problems.append('규칙 목록에 연결한 필수 검사가 없습니다')
    elif not gated and 'FORMAL_GUARD_SHA256' in os.environ:
        problems.append(f'FORMAL_GUARD_SHA256이 설정돼 있는데 {INVENTORY}이 없습니다. 채택한 규칙 목록을 복구하세요')
    missing = required - locked
    # completion_problems has already named missing axis features.
    if record and (unreported := missing - (axis_features(adopted[1]) if gated else set())):
        problems.append(f"규칙 목록에 필요한 기능이 설치돼 있지 않습니다: {' '.join(sorted(unreported))}")

    if problems:
        status, summary = 'misconfigured', '아래 항목을 고친 뒤 다시 진단하세요'
    elif record:
        status, summary = 'configured', '도구와 설정이 일치합니다. 검사는 실행하지 않았으며 검증 통과가 아닙니다'
    elif adopted:
        status, summary = 'not-installed', ('규칙 목록은 있지만 공통 도구가 없습니다. '
                                            '다른 실행기로 같은 항목을 확인하는 제품은 설치하지 않아도 됩니다')
    else:
        status, summary = 'not-adopted', '규칙 목록과 공통 도구가 없습니다. 지금 설치할 것은 없으며 검증 통과를 뜻하지 않습니다'
    lines = [f'상태: {status}: {summary}', *(f'- {problem}' for problem in problems)]

    if adopted:
        lines.extend(_adoption_lines(root, adopted))
    if status == 'not-adopted':
        lines.extend([
            '도입 수준은 업무 규칙별로 정합니다 (docs/how-to/AGENTS.md의 "검증 도입 수준").',
            '  최소: 기존 단위·통합 시험만 씁니다.',
            '  표준: 기존 시험 명령에 실제 구현의 속성 검사를 더합니다. 순서·원자성이 결과를 바꾸는 규칙만 설계 검증을 더합니다.',
            '  고위험: 설계 검증, 결함 주입, 보호 기준까지 연결합니다. 공통 도구를 쓰려면 '
            f'{INVENTORY}을 채택한 뒤 다시 진단하세요.'])
    elif status != 'configured':
        # Installation refuses modified or missing managed files, so repair comes first.
        if (record and intact and missing) or (not record and (required or traces)):
            if required:
                lines.append(f"최소 기능: {' '.join(sorted(required))}")
                lines.append('언어 어댑터(python·tlc 등)와 선택 도구는 명세 명령이 쓰는 것만 추가합니다.')
            features = ' '.join(sorted(required | locked)) or '<쓸 기능>'
            commit = record['commit'] if record else '<채택할 템플릿 전체 커밋 ID>'
            lines.extend(['설치 (해당 커밋의 템플릿 저장소에서 실행):',
                          f'  uv run --script {INSTALLER} install "{root.as_posix()}" --commit {commit} '
                          f'--features {features}'])
        elif record and not intact:
            lines.append(f"커밋 {record['commit']}의 파일로 복구한 뒤 다시 진단하세요.")
        if required:
            lines.extend(setup_lines(adopted[0]))
    print('\n'.join(lines))
    return 0 if status in ('configured', 'not-adopted') else 1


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
    cmd = commands.add_parser('diagnose', allow_abbrev=False, help='파일을 바꾸지 않고 필요한 설정을 진단')
    cmd.add_argument('project', type=Path, nargs='?', default=Path('.'))
    cmd.set_defaults(commit=None)
    args = parser.parse_args()
    try:
        if args.commit is not None and not COMMIT.fullmatch(args.commit):
            raise ValueError('전체 커밋 ID가 필요합니다')
        root = args.project.resolve(strict=True)
        data = local(root, LOCK)
        previous = read_lock(data, installing=args.action == 'install') if data is not None else None
        if args.action == 'install':
            return install(root, previous, args)
        if args.action == 'diagnose':
            return diagnose(root, previous)
        if not previous:
            raise ValueError(f'{LOCK} 누락')
        return check(root, previous, args)
    except (OSError, ValueError, tarfile.TarError) as error:
        print(f'formal-kit: {error}', file=sys.stderr)
        return 2
    except ImportError as error:  # A partial product copy lacks the modules that read the rule list.
        print(f'formal-kit: {error}. 템플릿 저장소의 {INSTALLER}로 실행하세요', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
