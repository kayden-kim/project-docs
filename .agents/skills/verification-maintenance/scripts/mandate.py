"""The dispatcher supplies this file, never the plan or an option chosen by the worker.

Keep the sibling directory under the dispatcher's account and mount it read-only for the worker.
This checks the delegated task, not the identity of the OS user or what a test program can do.
"""

from datetime import datetime
from pathlib import Path
import time

from comparison import ids, text
from evidence import digest, read
from gates import command
from scope import covers, validate_permissions


DECISIONS = ('condition_approvals', 'required_approvals', 'scope_approval', 'scope_sources', 'exceptions',
             'known_failures', 'minimums', 'required_replacements')
FIELDS = {'project', 'scope', 'purpose', 'deadline', 'seconds', 'max_commands', 'tests', 'product', 'approval',
          'protected_paths', 'reduce', 'suites', 'required', 'protected', 'external', 'extra_commands', *DECISIONS}


def _read(project, key):
    path = project.parent / '.maintenance-grants' / project.name / (key + '.json')
    if not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1:
        raise ValueError(f'위임 담당자가 별도로 발급한 일반 파일이 필요합니다: {path}')
    grant = read(path)
    extension = grant.pop('extension', None)
    if grant.keys() - FIELDS or Path(grant['project']) != project:
        raise ValueError(f'{path}: 위임 대상 또는 허용 필드 불일치')
    return grant, extension


def _limit(grant, started):
    deadline = datetime.fromisoformat(text(grant['deadline']))
    seconds = grant['seconds']
    if not deadline.tzinfo or type(seconds) is not int or seconds <= 0:
        raise ValueError('위임에는 시간대를 포함한 절대 마감과 양의 누적 예산(초)이 필요합니다.')
    return min(deadline.timestamp(), datetime.fromisoformat(started).timestamp() + seconds)


def _validate(plan, grant):
    if plan['scope'] != grant['scope'] or plan.setdefault('purpose', grant['purpose']) != grant['purpose']:
        raise ValueError('위임한 범위 ID 또는 실행 목적과 다릅니다.')
    if grant['purpose'] not in ('operation', 'exercise') or type(grant['reduce']) is not bool:
        raise ValueError('위임에 실행 목적과 시험 축소 허용 여부를 명시하세요.')
    if type(grant.get('max_commands', 1)) is not int or grant.get('max_commands', 1) <= 0:
        raise ValueError('max_commands는 누적 실행 명령 수의 양의 정수 한도입니다.')
    if (plan['suites'] != grant['suites'] or plan['required'] != grant['required']
            or not set(ids(grant['protected'])) <= set(plan.get('protected', ()))):
        raise ValueError('위임한 묶음·필수 단계 또는 보호 검사가 실행 계획과 다릅니다.')
    for field in DECISIONS:
        if plan.get(field) != grant.get(field):
            raise ValueError(f'{field}: 위임 담당자가 확인한 기준과 다릅니다.')
    for argv in grant.get('extra_commands', []):
        command(argv)
    allowed = {name: grant.get(name, []) for name in ('tests', 'product')}
    if 'approval' in grant:
        allowed['approval'] = grant['approval']
    if any(allowed.values()):
        validate_permissions(dict(allowed, protected=grant.get('protected_paths', [])))
    requested = plan.get('permissions', {})
    for kind in ('tests', 'product'):
        for path in requested.get(kind, ()):
            if not any(covers(entry, path) for entry in allowed[kind]):
                raise ValueError(f'{kind}: 위임을 벗어난 수정 경로: {path}')
    if requested.get('product') and requested['approval'] != grant.get('approval'):
        raise ValueError('제품 수정 근거가 위임과 다릅니다.')
    if requested and set(grant.get('protected_paths', ())) - set(requested.get('protected', ())):
        raise ValueError('위임한 보호 경로가 빠졌습니다.')


def issue(project, state, args):
    grant, extension = _read(project, state['id'])
    if extension is not None:
        raise ValueError('연장은 시작한 실행에만 별도로 승인합니다.')
    _validate(state['plan'], grant)
    start = datetime.fromisoformat(state['started']).timestamp()
    deadline = min(_limit(grant, state['started']), start + (21600 if args.seconds is None else args.seconds))
    reserve = args.reserve if args.reserve is not None else min(300, max(0, int((deadline - start) / 5)))
    if not 0 <= reserve < deadline - time.time():
        raise ValueError('마감 전 실행 시간과 그보다 짧은 마감 여유가 필요합니다.')
    state.update(grant_sha=digest(grant), plan_sha=digest(state['plan']), original_deadline=deadline,
                 deadline=deadline, reserve=reserve, max_commands=grant.get('max_commands'), reduce=grant['reduce'],
                 extra_commands=grant.get('extra_commands', []))
    return grant.get('external', [])


def verify(project, state):
    grant, extension = _read(project, state['id'])
    if digest(grant) != state['grant_sha']:
        raise ValueError('시작할 때 고정한 위임이 바뀌었습니다.')
    _validate(state['plan'], grant)
    if (state['external']['issued'] != grant.get('external', [])
            or state['max_commands'] != grant.get('max_commands') or state['reduce'] != grant['reduce']
            or state['extra_commands'] != grant.get('extra_commands', [])
            or state['original_deadline'] > _limit(grant, state['started'])):
        raise ValueError('위임과 실행 한도가 다릅니다.')
    limit = state['original_deadline']
    if extension is not None:
        if extension.keys() != {'deadline', 'seconds', 'reason'}:
            raise ValueError('연장에는 절대 마감, 최초 시작부터의 누적 초와 승인 근거만 지정합니다.')
        text(extension['reason'])
        limit = _limit(extension, state['started'])
        if limit <= state['original_deadline']:
            raise ValueError('연장 승인이 최초 마감보다 늦지 않습니다.')
    if state['deadline'] > limit:
        raise ValueError('승인된 마감과 누적 실행 한도를 초과합니다.')
    return extension if limit > state['deadline'] and extension != state.get('extension') else None


def resume(state, args, extension):
    ceiling = _limit(extension, state['started']) if extension else state['deadline']
    now = time.time()
    deadline = ceiling if args.seconds is None else now + args.seconds
    reserve = state['reserve'] if args.reserve is None else args.reserve
    if deadline > ceiling or deadline <= now or reserve < state['reserve']:
        raise ValueError('재개로 마감 연장·마감 여유 축소를 할 수 없습니다. 위임 담당자의 별도 연장이 필요합니다.')
    if extension:
        state['extension'] = extension
    state.update(deadline=deadline, reserve=reserve)


def check_command(state, argv):
    if argv not in state['extra_commands'] and not any(argv == s['command'] for s in state['plan']['suites'].values()):
        raise ValueError('관찰·재현 명령을 위임의 extra_commands에 먼저 승인받으세요.')
