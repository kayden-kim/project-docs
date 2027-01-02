"""One transition table for the command dispatcher and read-only operator guidance."""

from datetime import datetime, timezone
from pathlib import Path
import time

from evidence import fingerprint
from runtime import busy, running
from verdict import accepted, expected, guard_conditions


LABELS = {'planned': '시작 전', 'active': '진행', 'trial': '실험 중', 'interrupted': '중단',
          'ready': '최종 대조 대기', 'complete': '완료', 'closed': '미완료 종료', 'damaged': '기록 손상'}
ACTIONS = {'planned': ('start',), 'active': ('before', 'probe', 'notes', 'finish', 'stop', 'close'),
           'trial': ('probe', 'notes', 'reject', 'defer', 'stop', 'close'), 'interrupted': ('resume', 'close'),
           'ready': ('check', 'close'), 'complete': ('check',), 'closed': (), 'damaged': ('close',)}


def pending(state):
    last = state['changes'][-1] if state['changes'] else None
    return last if last and last['decision'] == 'open' else None


def stage(state, stopped, clock):
    row = pending(state)
    if state['complete']:
        phase = 'complete'
    elif state.get('closed'):
        phase = 'closed'
    elif state['interrupted'] or stopped or clock >= state['deadline']:
        phase = 'interrupted'
    elif state['ready']:
        phase = 'ready'
    else:
        phase = 'trial' if row else 'active'
    trial = None
    if row:
        trial = 'broken' if row.get('broken') or state['interrupted'] else 'review' if 'after' in row else 'before'
    actions = list(ACTIONS[phase])
    if phase == 'trial' and trial != 'broken':
        if trial == 'before':
            actions.insert(0, 'after')
        elif not row['result']['issues']:
            actions.insert(0, 'accept')
    if phase == 'ready' and not accepted(state) and 'review' not in state['finals'][-1]:
        actions.insert(0, 'review')
    if phase in ('trial', 'active') and clock >= state['deadline'] - state['reserve']:
        actions = [a for a in actions if a not in ('before', 'probe', 'after', 'accept')]
        actions.append('resume')
    return phase, trial, actions


def authorize(state, args, folder):
    phase, trial, actions = stage(state, (folder / 'STOP').exists(), time.time())
    if not any(getattr(args, name) for name in actions):
        how = ', '.join('--' + name for name in actions) or '없음'
        raise ValueError(f'{LABELS[phase]}: 지금 허용하는 명령은 {how}입니다.')


def check_copies(state):
    """Only copies still needed for the next transition must remain present."""
    row = pending(state)
    if row and not (row.get('broken') or state['interrupted']):
        for name, key in (('before', 'base'), ('after', 'target')):
            if name in row and row[key] != state['initial'] and fingerprint(Path(row[name]), state) != row[key]:
                raise ValueError(f'{name} 실험 사본의 내용이 달라졌습니다.')
    elif not row and accepted(state) and not state['ready']:
        if fingerprint(Path(accepted(state)[-1]['after']), state) != expected(state):
            raise ValueError('마지막 채택 사본의 내용이 달라졌습니다.')


def describe(project, key, folder, journal, active, restore, verify):
    """Never create a lock, clear a marker, rewrite a journal or fold history for a query."""
    clock = time.time()
    owner = active.read_text(encoding='utf-8') if active.exists() else None
    checks = dict(active=owner, locked=busy(project), running=running(folder / 'RUNNING'), stop=(folder / 'STOP').exists())
    manual = ['우선 작업·사용자 변경과의 충돌, 공유 자원·전용 임시 경로의 소유권을 확인하세요.',
              '위임 범위와 종료 시각·시간대·잔여 비용을 다시 확인하세요.']
    blockers = []
    result = dict(id=key, phase='planned', trial=None, checks=checks, manual=manual, blockers=blockers)
    actions = list(ACTIONS['planned'])
    if checks['locked'] or checks['running']:
        blockers.append('잠금 또는 잔여 프로세스가 있습니다. 다른 작업을 종료하지 마세요.')
    if journal.exists() or folder.exists() or owner == key:
        try:
            state = restore(journal, folder)
            phase, trial, actions = stage(state, checks['stop'], clock)
            result.update(phase=phase, trial=trial, scope=state['plan']['scope'], status=state['status'],
                          scope_name=state['plan'].get('scope_name', state['plan']['scope']),
                          deadline=datetime.fromtimestamp(state['deadline'], timezone.utc).isoformat(),
                          remaining_seconds=max(0, int(state['deadline'] - clock)), reserve=state['reserve'])
            if owner != key and phase not in ('complete', 'closed'):
                raise ValueError('활성 실행과 저널이 다릅니다.')
            if not blockers:
                verify(folder, state, recovering=state['interrupted'])
                checks['evidence'] = 'verified'
                try:
                    tree = fingerprint(project, state)
                    checks['input'] = ('target' if tree == expected(state) else 'original'
                                       if tree == state['initial'] else 'changed')
                    if tree not in (state['initial'], expected(state)):
                        raise ValueError('원본 입력이 바뀌었습니다. 사용자 변경을 되돌리지 마세요.')
                    if tree != state['initial']:
                        actions = [a for a in actions if a not in ('before', 'after', 'accept', 'probe')]
                    if tree != expected(state):
                        actions = [a for a in actions if a not in ('finish', 'check', 'review')]
                        blockers.append('검증한 변경이 아직 원본에 반영되지 않았습니다.')
                except (OSError, ValueError) as exc:
                    checks['input'] = 'changed'
                    blockers.append(str(exc))
                    actions = [a for a in actions if a in ('stop', 'close', 'defer', 'reject')]
                try:
                    if checks['input'] == 'original' or trial:
                        check_copies(state)
                        checks['copies'] = 'verified'
                except (OSError, ValueError) as exc:
                    checks['copies'] = 'changed'
                    blockers.append(str(exc))
                    actions = [a for a in actions if a not in ('resume', 'before', 'after', 'accept')]
                if 'finish' in actions:
                    try:
                        guard_conditions(state)
                    except ValueError as exc:
                        blockers.append(str(exc))
                        actions.remove('finish')
            if phase == 'interrupted':
                manual.append('재개 전 남은 시간과 마감 여유를 재승인받아 --seconds와 --reserve에 지정하세요.')
            elif phase in ('active', 'trial'):
                manual.append('선택 실행은 호출자까지 영향 범위를 확인하고, 검증 코드가 바뀌면 반례 검출을 재확인하세요.')
            elif phase in ('ready', 'complete', 'closed'):
                manual = ['검토 근거를 재사용할 때 입력·환경과 단언을 대조하세요. 개별 시간 차이와 전체 실측 절감을 구분하세요.']
                result['manual'] = manual
        except (OSError, ValueError, TypeError, KeyError) as exc:
            blockers.append(str(exc))
            checks['evidence'] = 'unverified'
            result['phase'] = 'damaged'
            actions = list(ACTIONS['damaged']) if owner == key else []
            manual.append('잠금 해제와 잔여 프로세스 종료를 확인하고 손상된 원본을 보존하세요.')
    elif owner:
        actions = []
        blockers.append('다른 활성 실행: ' + owner)
    if checks['locked'] or checks['running']:
        actions = ['stop'] if owner == key else []
    return dict(result, allowed=['--' + name for name in actions])


def lines(data):
    checks = data['checks']
    yield f"{data['id']} · {data.get('scope_name', '')} · {LABELS[data['phase']]}"
    if 'deadline' in data:
        yield f"마감 {data['deadline']} · 남은 시간 {data['remaining_seconds']}초 · 마감 여유 {data['reserve']}초"
    yield f"잠금 {'사용 중' if checks['locked'] else '없음'} · 잔여 프로세스 {'있음' if checks['running'] else '없음'}"
    values = {'target': '최종 지문 일치', 'original': '최초 지문 일치', 'changed': '변경 또는 확인 불가', 'verified': '대조 완료'}
    for key, label in (('input', '원본'), ('copies', '실험 사본'), ('evidence', '실행 근거')):
        yield f"{label}: {values.get(checks.get(key), '미확인')}"
    for issue in data['blockers']:
        yield '제약: ' + issue
    for item in data['manual']:
        yield '직접 확인: ' + item
    yield '허용 명령: ' + (', '.join(data['allowed']) or '없음')
