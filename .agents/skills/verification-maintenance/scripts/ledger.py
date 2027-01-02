"""Persist only closed runs in the cross-run history; a trial is not a deployment."""

from comparison import text
from evidence import digest, now, read, write
from gates import identifier


VERSION = 1


def load(path):
    record = read(path)
    if not isinstance(record, dict) or type(record.get('version')) is not int or record['version'] != VERSION:
        raise ValueError(f'{path}: 이력 형식이 다릅니다. 작성한 버전의 도구로 확인하세요.')
    if record['id'] != path.stem:
        raise ValueError(f'{path}: 실행 ID 불일치')
    return record


def _folder(store, scope):
    path = store / 'history' / digest(scope)
    if path.resolve() != path:
        raise ValueError('이력 경로는 실행 저장소 안에 있어야 합니다.')
    return path


def history(store, scope, current):
    records = []
    for path in _folder(store, scope).glob('*.json'):
        if path.stem == current:
            continue
        item = load(path)
        record = item['summary']
        if (path.resolve() != path or item['scope'] != scope or record['id'] != item['id']
                or digest(record) != item['digest']):
            raise ValueError(f'{path}: 이력 요약의 범위·ID·내용 불일치')
        records.append(record)
    return sorted(records, key=lambda r: r['started'])


def archive(store, state):
    scope = state['plan']['scope']
    data = state['summary']
    write(_folder(store, scope) / (state['id'] + '.json'), dict(
        version=VERSION, id=state['id'], scope=scope, complete=state['complete'], summary=data, digest=digest(data)))


def abandon(folder, active, reason, error):
    """Caller holds the worktree lock and has checked for a surviving command. Do not edit damaged data."""
    reason = text(reason)
    note = folder / 'interrupted.md'
    message = f'미완료 · 채택 불가: {reason}\n\n기록 손상 또는 중단: {error}\n\n종료: {now()}\n'
    write(note, message)
    active.unlink()
    return note


def update_candidate(state, candidate, status, reason):
    key = candidate['id']
    state['candidates'] = [row for row in state['candidates'] if row['id'] != key]
    state['candidates'].append(dict(candidate, status=status, reason=text(reason)))


def select_candidate(state, change, base):
    name = change.get('candidate', change['id'])
    kind = {'repair': 'failure', 'coverage': 'gap'}.get(change['goal'], 'cost')
    row = next((r for r in state['candidates'] if r['id'] == name), None)
    held = next((r for r in state['analysis']['deferrals'] if r['id'] == name), None)
    if row is None:
        # Experiments without a manual priority estimate still acquire a stable deferral key.
        fingerprint = digest([base, state['machine'], state['plan']['conditions'], sorted(change['files'])])
        row = dict(id=name, kind=kind, status='open', reason=change['change'], fingerprint=fingerprint)
        if held and not held['fingerprint'].startswith('auto:'):
            raise ValueError(f'{name}: 직접 기록한 보류 지문에는 새 근거가 필요합니다.')
        row['fingerprint'] = 'auto:' + fingerprint
    if row['status'] != 'open' or (held and held['fingerprint'] == row['fingerprint']):
        raise ValueError(f'{name}: 같은 조건에서 보류한 후보입니다. 새 입력·원인 근거부터 기록하세요.')
    if any(item['candidate']['id'] == name and item['decision'] == 'keep' for item in state['changes']):
        raise ValueError(f'{name}: 이미 채택한 후보입니다.')
    return row


def update_notes(state, notes):
    if not isinstance(notes, dict) or not notes or notes.keys() - {'candidates', 'defects'}:
        raise ValueError('수동 기록은 후보와 결함에만 허용됩니다.')
    changes = {}
    for field, rows in notes.items():
        keys = {identifier(row['id']) if field == 'candidates' else text(row['id']) for row in rows}
        if len(keys) != len(rows):
            raise ValueError(f'{field}: 중복 ID')
        if field == 'candidates':
            for row in rows:
                if row['status'] not in ('open', 'defer') or text(row['fingerprint']).startswith('auto:'):
                    raise ValueError('후보에 직접 기록할 수 있는 상태는 open, defer입니다. auto:는 예약 지문입니다.')
                if row['status'] == 'open' and any(r['id'] == row['id'] and r['fingerprint'] == row['fingerprint']
                                                   for r in state['analysis']['deferrals']):
                    raise ValueError('보류 조건이 달라지지 않았습니다.')
                if any(item['candidate']['id'] == row['id'] and item['decision'] in ('keep', 'open')
                       for item in state['changes']):
                    raise ValueError('진행 중이거나 채택한 후보의 지문과 비용을 변경할 수 없습니다.')
        else:
            previous = {r['id']: r for r in state['analysis']['defects']}
            for defect in rows:
                test, status = text(defect['test']), defect['status']
                old = previous.get(defect['id'])
                if old and old['test'] != test:
                    raise ValueError('결함 ID의 회귀 검사를 교체할 수 없습니다.')
                if status == 'verified_in_trial':
                    if not any(item['decision'] == 'keep' and item['change']['goal'] == 'repair'
                               and item['result']['before'].get(test) == 'failed'
                               and item['result']['after'].get(test) == 'passed' for item in state['changes']):
                        raise ValueError(f'{test}: 수정 전 실패·수정 후 통과 기록이 없습니다.')
                elif status == 'reopened':
                    if not old or old['status'] not in ('fixed', 'reopened'):
                        raise ValueError('기존에 수정한 결함만 다시 열 수 있습니다.')
                elif status != 'open' or old and old['status'] == 'fixed':
                    raise ValueError('최종 대조 전에는 fixed를 제출할 수 없습니다. 재발은 reopened로 기록하세요.')
        changes[field] = [old for old in state[field] if old['id'] not in keys] + rows
    state.update(changes)


def certify(state):
    for row in state['defects']:
        if row['status'] == 'verified_in_trial':
            row['status'] = 'fixed'
    for change in state['changes']:
        if change['decision'] == 'keep':
            update_candidate(state, change['candidate'], 'done', '최종 원본과 필수 검사 대조 완료')
    state.update(complete=True, checked_at=now(), status='최종 원본·입력·필수 검사 대조 완료')
