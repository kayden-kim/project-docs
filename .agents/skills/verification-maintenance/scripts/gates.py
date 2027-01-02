"""Decide whether each required final step is backed by evidence of its own run, not by its exit code alone.

    plan['required'] = {
        'lint': {'kind': 'command', 'command': ['just', 'lint']},
        'api': {'kind': 'tests', 'format': 'junit', 'command': [..., '{result}'], 'tests': ['shop.Cart.adds']},
        'release': {'kind': 'group', 'steps': {
            'rules': {'kind': 'properties', 'command': ['just', 'formal-verify'], 'completion': True,
                      'result': '.work/reports/formal/properties.json', 'tests': ['cart/limit']}}}}

`command` is for builds and linters, whose exit code is their whole verdict. `tests` names the cases that must pass,
with the IDs that readers.py returns. `formal` and `properties` read the project runner's receipt. The project's own
completion command owns the coverage and guard policy; a gate only checks that its decision belongs to this run.
"""

from datetime import datetime
from pathlib import Path
import re

from comparison import ids, text
from readers import FORMATS


RUNNER = {'formal': 'formal', 'properties': 'property'}
# Required and optional fields of each kind.
FIELDS = {
    'command': ({'command'}, set()),
    'tests': ({'command', 'format', 'tests'}, {'result'}),
    'formal': ({'command', 'result', 'tests', 'completion'}, set()),
    'properties': ({'command', 'result', 'tests', 'completion'}, set()),
    'group': ({'steps'}, set()),
}
# Verdicts that do not block a wider suite. A mandatory case accepts only `passed`.
HARMLESS = {'passed', 'skipped', 'expected_failure'}


def identifier(name):
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', text(name)):
        raise ValueError(f'영문 소문자·숫자로 시작하는 실행 ID가 필요합니다: {name}')
    return name


def command(args):
    if not isinstance(args, list) or not args or not all(text(arg) for arg in args):
        raise ValueError('명령은 비어 있지 않은 인수 배열이어야 합니다.')
    return args


def validate_required(plan):
    """Raise ValueError unless every required step states what would prove it. An empty map needs no extra step."""

    names, commands = set(plan['suites']), set()

    def visit(steps):
        for name, spec in steps.items():
            if identifier(name) in names:
                raise ValueError(f'{name}: 검증 묶음과 필수 단계의 이름은 서로 달라야 합니다.')
            names.add(name)
            if not isinstance(spec, dict):
                raise ValueError(f'{name}: 명령 배열 대신 kind와 command를 지정하세요.')
            kind = text(spec.get('kind'))
            if kind not in FIELDS:
                raise ValueError(f"{name}: 지원하지 않는 kind: {kind} (지원: {', '.join(FIELDS)})")
            needed, optional = FIELDS[kind]
            given = spec.keys() - {'kind'}
            if not needed <= given or given - needed - optional:
                raise ValueError(f"{name}: {kind}의 필드 누락 {sorted(needed - given)}, "
                                 f'지원하지 않는 필드 {sorted(given - needed - optional)}')
            if kind == 'group':
                if not isinstance(spec['steps'], dict) or not spec['steps']:
                    raise ValueError(f'{name}: 하나 이상의 단계가 필요합니다.')
                visit(spec['steps'])
                continue
            argv = tuple(command(spec['command']))
            if argv in commands:
                raise ValueError(f'{name}: 같은 필수 명령을 두 번 실행합니다. 한 단계로 합치세요.')
            commands.add(argv)
            if kind == 'command':
                continue
            if not ids(spec['tests']):
                raise ValueError(f'{name}: 반드시 통과할 검사 ID가 필요합니다.')
            if kind == 'tests' and (spec['format'] not in FORMATS or spec['format'] in RUNNER):
                raise ValueError(f'{name}: 일반 시험의 결과 형식이 필요합니다. 설계·구현 검사는 전용 kind를 쓰세요.')
            if 'result' in spec:
                path = Path(text(spec['result']))
                if path.anchor or '..' in path.parts:
                    raise ValueError(f'{name}: 프로젝트 내부의 원본 경로가 필요합니다.')
            if kind in RUNNER and (type(spec['completion']) is not bool or spec['result'] == 'stdout'):
                raise ValueError(f'{name}: 실행 기록 파일과 completion(true 또는 false)이 필요합니다.')

    if not isinstance(plan['required'], dict):
        raise ValueError('필수 단계는 이름별 객체여야 합니다.')
    visit(plan['required'])


def _steps(steps):
    for name, spec in steps.items():
        if spec['kind'] == 'group':
            yield from _steps(spec['steps'])
        else:
            yield name, spec


def expand_required(plan):
    """List (name, spec) once per command of a validated plan, in declaration order, groups depth first.

    A runner step also gets its `format`. The completion decision must name the receipt it covers.
    """
    return [(name, dict(spec, format=spec['kind']) if spec['kind'] in RUNNER else spec)
            for name, spec in _steps(plan['required'])]


def shared_steps(plan):
    """A gate may judge the same final receipt, never a prior attempt or a different output."""
    def identity(spec):
        return tuple(spec['command']), spec.get('format'), spec.get('result')

    suites = {identity(spec): name for name, spec in plan['suites'].items()}
    return {name: suites[identity(spec)] for name, spec in expand_required(plan)
            if spec['kind'] != 'command' and identity(spec) in suites}


def _runner_issue(spec, row):
    if not spec['completion']:
        if row['inventory_hash']:
            return '규칙 목록이 있는 단계는 completion: true인 프로젝트 완료 명령이 필요합니다'
        return None
    digest = row['files']['result']
    done = row['completion']
    if not isinstance(done['reports'], dict) or not done.get('attempt'):
        return '완료 시도 ID 또는 대상 기록이 없습니다'
    if done.get('summary_hash') != row['files']['summary.json']:
        return '완료 판정에 사용한 집계 보고서와 이번 원본의 지문이 다릅니다'
    started, at, ended = (datetime.fromisoformat(value) for value in (row['started'], done['at'], row['ended']))
    if not started <= at <= ended:
        return '이번 명령에서 만든 완료 판정이 아닙니다'
    if done['reports'].get(spec['kind']) != digest:
        return '완료 판정에 사용한 원본과 이번 실행 기록이 다릅니다'
    return None


def gate_issue(spec, row):
    """Why this step is not complete, or None.

    `row` includes the captured completion decision, not a path into a mutable runner output.
    """
    if row.get('error') or row['interruption'] or row['code'] != 0:
        return row.get('error') or row['interruption'] or f"종료 코드 {row['code']}"
    kind, cases = spec['kind'], row['cases']
    if kind == 'command':
        return None
    unmet = [f"{test} ({cases.get(test, '미수집')})" for test in spec['tests'] if cases.get(test) != 'passed']
    if unmet:
        return '필수 검사의 통과 근거 없음: ' + ', '.join(unmet)
    allowed = HARMLESS if kind == 'tests' else {'passed'}
    if blocked := [f'{test} ({status})' for test, status in cases.items() if status not in allowed]:
        return '실패·불안정 또는 미실행 검사: ' + ', '.join(blocked)
    # The completion command may reuse a design proof whose inputs match. It never reuses a product check.
    if row['reused'] and not (kind == 'formal' and spec['completion']):
        return '이번 명령이 직접 실행하지 않은 결과를 재사용했습니다'
    if kind == 'tests':
        return None
    try:
        return _runner_issue(spec, row)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return f'완료 판정을 확인할 수 없습니다: {error!r}'
