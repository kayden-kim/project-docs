"""Collect command receipts in fresh directories; never infer success from a log file."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import tempfile
import time

from comparison import GOALS, LAYERS, ids, layer, text, validate_coverage
from gates import RUNNER, command, identifier, validate_required
from readers import FORMATS, decode, parse_results
from runtime import execute, observe
from scope import select_suites, validate_scope


def read(path):
    return decode(Path(path).read_text(encoding='utf-8-sig'))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()).hexdigest()


def checksum(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink > 1:
        raise ValueError(f'독립된 실행 원본이 아닙니다: {path}')
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write(path, value, *, compact=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or (path.exists() and path.stat().st_nlink > 1):
        raise ValueError(f'공유 파일을 덮어쓸 수 없습니다: {path}')
    if not isinstance(value, str):
        options = {'separators': (',', ':')} if compact else {'indent': 2}
        value = json.dumps(value, ensure_ascii=False, allow_nan=False, **options) + '\n'
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', encoding='utf-8', newline='\n', delete=False) as fp:
        fp.write(value)
        size = fp.tell()
    os.replace(fp.name, path)
    return size


def validate_plan(plan):
    text(plan['scope'])
    text(plan['conditions'])
    if plan.keys() - {'scope', 'conditions', 'suites', 'required', 'protected', 'coverage', 'minimums',
                      'permissions', 'impact', 'exceptions', 'known_failures', 'condition_approvals',
                      'scope_name', 'scope_sources', 'scope_approval', 'purpose', 'verification',
                      'required_approvals', 'required_replacements'}:
        raise ValueError('초안과 미확인 항목을 검토하고 실행 계획의 필드만 제출하세요.')
    if not plan['suites'] or not isinstance(plan['suites'], dict) or not isinstance(plan['required'], dict):
        raise ValueError('최소 한 묶음과 추가 필수 명령 목록이 필요합니다.')
    for name, spec in plan['suites'].items():
        identifier(name)
        command(spec['command'])
        if spec.keys() - {'layer', 'command', 'format', 'result'}:
            raise ValueError(f'{name}: 지원하지 않는 검증 묶음 필드')
        if spec['format'] not in FORMATS or spec['layer'] not in LAYERS:
            raise ValueError(f'{name}: 결과 형식 또는 검증 계층 확인 필요')
        if RUNNER.get(spec['format'], spec['layer']) != spec['layer']:
            raise ValueError('설계·구현 검사 계층이 일치하지 않습니다.')
        if 'result' in spec:
            path = Path(text(spec['result']))
            if path.anchor or '..' in path.parts:
                raise ValueError('프로젝트 내부의 원본 경로가 필요합니다.')
    validate_required(plan)
    validate_coverage(plan)
    validate_scope(plan)
    if 'purpose' in plan and plan['purpose'] not in ('operation', 'exercise'):
        raise ValueError('purpose: 실제 위임은 operation, 격리 평가·계측은 exercise입니다.')
    import detection
    import policy
    detection.validate(plan)
    policy.validate(plan)
    for field in ('known_failures', 'condition_approvals'):
        entries = plan.get(field, {})
        if not isinstance(entries, dict):
            raise ValueError(f'{field}: ID별 근거가 필요합니다.')
        for key, value in entries.items():
            text(key)
            text(value)
            if field == 'known_failures':
                layer(plan, key)
                if key in plan.get('exceptions', {}) or not any(key in row['tests'] for row in plan['coverage'].values()):
                    raise ValueError(f'{key}: 관찰 조건에 연결된 실제 실패만 분리할 수 있습니다.')


def validate_change(plan, item):
    identifier(item['id'])
    text(item['change'])
    speed = item['goal'] == 'speed'
    if 'candidate' in item:
        identifier(item['candidate'])
    if item['goal'] not in GOALS or item.keys() - {
            'id', 'candidate', 'change', 'goal', 'files', 'reductions', 'add', 'rounds', 'warmups', 'suites', 'replays',
            'estimate'}:
        raise ValueError('변경 명세의 목적과 필드를 확인하세요. 수동 실행 결과는 받지 않습니다.')
    if 'estimate' in item:
        estimate = item['estimate']
        required = {'trial_ms', 'final_ms', 'evidence'}
        if (not isinstance(estimate, dict) or not required <= estimate.keys() <= required | {'savings_ms'}
                or any(type(v) is not int or v < 0 for k, v in estimate.items() if k != 'evidence')
                or not estimate['trial_ms'] or not estimate['final_ms']):
            raise ValueError('estimate: 실험·최종 검사 예상 시간과 산출 근거가 필요합니다.')
        text(estimate['evidence'])
    files = ids(item['files'])
    if (not files or len({os.path.normcase(p) for p in files}) != len(files)
            or any(Path(p).anchor or '..' in Path(p).parts or '\\' in p or p == '.' or Path(p).as_posix() != p
                   for p in files)):
        raise ValueError('변경할 프로젝트 내 파일 목록을 먼저 고정하세요.')
    for key, minimum in [('rounds', 3 if speed else 1), ('warmups', 1 if speed else 0)]:
        val = item.setdefault(key, minimum)
        if type(val) is not int or val < minimum:
            raise ValueError(f'{key}: {minimum} 이상이어야 합니다.')
    for old, repl in item.get('reductions', {}).items():
        layer(plan, old)
        layer(plan, repl['to'])
        text(repl['reason'])
    for key, tests in item.get('add', {}).items():
        if item['goal'] != 'coverage' or key not in plan['coverage']:
            raise ValueError(f'{key}: 고정한 조건을 보강할 때만 검사를 추가합니다.')
        for test in ids(tests):
            layer(plan, test)
    item['suites'] = select_suites(plan, item)


def environment():
    # Per-command scratch space changes cache behavior. Do not pair timings with inherited temp directories.
    return [platform.platform(), platform.machine(), platform.python_version(), digest(platform.node()), os.cpu_count(),
            'private-command-temp']


def snapshot(root, state):
    start = time.perf_counter()
    revision, files = observe(root, stats=state['cost'])
    if revision != state.setdefault('revision', revision) or environment() != state['machine']:
        raise ValueError('기준 버전 또는 실행 환경이 달라졌습니다.')
    state['cost']['snapshot_ms'] += round((time.perf_counter() - start) * 1000, 3)
    state['cost']['snapshots'] += 1
    return files


def fingerprint(root, state):
    return digest(snapshot(root, state))


def budget(state, folder, final=False):
    remaining = state['deadline'] - time.time() - (0 if final else state['reserve'])
    if (folder / 'STOP').exists() or remaining <= 0:
        raise ValueError('중단 요청 또는 시간 부족: 새 명령을 실행하지 않습니다.')
    return remaining


def signature(path):
    if not path.exists():
        return None
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def runner_metadata(output, completion):
    data = read(output)
    fields = {'inventory_hash': data.get('inventory_hash')}
    if completion:
        decision = read(output.with_name('completion.json'))
        summary = read(output.with_name('summary.json'))
        axes = {'formal': summary, 'properties': summary['properties']}
        selected = 'properties' if 'selection' in data else 'formal'
        if (not all(isinstance(axis, dict) for axis in axes.values())
                or not isinstance(decision, dict) or not isinstance(decision.get('reports'), dict)
                or decision['reports'].keys() != {key for key, axis in axes.items() if axis['results']}
                or data['revision'] != summary['revision'] or data['inventory_hash'] != summary['inventory_hash']
                or data[selected if selected == 'properties' else 'results'] != axes[selected]['results']):
            raise ValueError('완료 판정의 범위·버전 또는 집계한 검사 결과가 이번 실행과 다릅니다.')
        fields['completion'] = decision
    return fields


def copy_fresh(source, output, old):
    if not source.is_file() or source.resolve() != source or signature(source) == old:
        raise ValueError(f'이번 명령의 새 실행 결과가 없습니다: {source}')
    shutil.copyfile(source, output)


def collect(folder, state, root, name, spec, side, warmup=False):
    """One command. The parent journal pins each result and its log separately."""
    final = side in ('final', 'required')
    budget(state, folder, final)
    if state.get('max_commands') is not None and state['sequence'] >= state['max_commands']:
        raise ValueError('위임받은 누적 검증 명령 수 한도에 도달했습니다.')
    run = Path(tempfile.mkdtemp(dir=folder / 'raw', prefix=name + '-'))
    output, log = run / 'result', run / 'output.log'
    result = spec.get('result')
    source = None
    if result and result != 'stdout':
        source = (root / result).resolve()
        source.relative_to(root)
        if source.is_relative_to(folder):
            raise ValueError('유지보수 기록은 시험 결과로 사용할 수 없습니다.')
        old = signature(source)
        if spec.get('completion'):
            decision = source.with_name('completion.json')
            summary = root / '.work/reports/formal-coverage/summary.json'
            previous = signature(decision), signature(summary)
    state['sequence'] += 1
    receipt = dict(sequence=state['sequence'], suite=name, side=side, warmup=warmup,
                   command=spec['command'], cwd=str(root),
                   format=spec.get('format'), path=run.relative_to(folder).as_posix(),
                   cases={}, workload={}, reused=False, files={})
    try:
        receipt.update(execute(spec['command'], root, output, log, budget(state, folder, final), folder / 'STOP'))
        if receipt['interruption']:
            state['interruptions'] = state.get('interruptions', 0) + 1
        if not receipt['interruption'] and 'format' in spec:
            started = time.perf_counter()
            if result == 'stdout':
                shutil.copyfile(log, output)
            elif source is not None:
                copy_fresh(source, output, old)
            if output.is_dir() and spec['format'] == 'junit' and output.resolve() == output:
                receipt['files'].update({'result/' + f.name: checksum(f) for f in output.glob('*.xml')})
            else:
                receipt['files']['result'] = checksum(output)
            receipt.update(parse_results(spec['format'], output, root))
            if spec['format'] in RUNNER:
                if spec.get('completion'):
                    for path, prior in zip((decision, summary), previous):
                        saved = run / path.name
                        copy_fresh(path, saved, prior)
                        receipt['files'][path.name] = checksum(saved)
                receipt.update(runner_metadata(output, spec.get('completion')))
            receipt['parse_ms'] = round((time.perf_counter() - started) * 1000, 3)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        receipt['error'] = str(exc)
        if 'code' not in receipt:
            receipt.update(code=None, elapsed_ms=0, interruption='launch')
    if log.exists():
        receipt['files']['output.log'] = checksum(log)
    return receipt


def verify_raw(folder, row):
    run = folder / row['path']
    if run.resolve() != run or run.parent != folder / 'raw':
        raise ValueError('실행 원본 위치 불일치')
    for file, expected in row['files'].items():
        if checksum(run / file) != expected:
            raise ValueError(f'실행 원본 변경: {run / file}')
    if row['format'] and not row.get('error') and not row['interruption']:
        output = run / 'result'
        if output.resolve() != output or (output.is_dir() and
                {'result/' + f.name for f in output.glob('*.xml')} != set(row['files']) - {'output.log'}):
            raise ValueError('실행 결과 경로 또는 파일 목록 변경')
        parsed = parse_results(row['format'], output, row['cwd'])
        if row['format'] in RUNNER:
            parsed.update(runner_metadata(output, 'completion.json' in row['files']))
        if any(row.get(key) != parsed.get(key) for key in parsed.keys() | {'timings', 'violations'}):
            raise ValueError('신고한 검사 결과와 원본 판정 불일치')


def now():
    return datetime.now(timezone.utc).isoformat()
