"""Persist only closed runs in the cross-run history; a trial is not a deployment.

    history/<scope digest>/<run>.json   one sealed archive per closed run; never deleted, the only source of truth
    history/<scope digest>.json         index derived from the archives; rebuilt whenever it is missing or damaged

The index pins every archive it has folded in, with a header of when the run took place, why and how it went. It also
keeps what later runs still need: the latest RECENT runs, the last complete run of each environment, every change of a
defect, the deferrals in force and failures nobody has cleared.
An archive is written before the index, so an interrupted close leaves an unlisted archive that the next read adds.
"""

from datetime import datetime
import re

from comparison import ids, layer, text
from evidence import digest, now, read, write
from gates import identifier
from portfolio import PROBLEMS, group_observations, judge
from scope import command_files, covers


# Journals and archives. Version 1 archives stay readable, but they never recorded a coverage attestation.
VERSION = 4
# An index of version 2 pinned the seals without headers. The next close or read under the lock adds them.
INDEX = 4
RECENT = 30
HEADER = ('id', 'environment', 'started', 'elapsed_ms', 'command_ms', 'complete')
# `auto:` is reserved. Without the scheme it is a version 1 fingerprint of the whole tree, which cannot be compared.
AUTO = 'auto:v2:'


def load(path):
    record = read(path)
    if not isinstance(record, dict) or type(record.get('version')) is not int or record['version'] != VERSION:
        raise ValueError(f'{path}: 이력 형식이 다릅니다. 작성한 버전의 도구로 확인하세요.')
    if record['id'] != path.stem:
        raise ValueError(f'{path}: 실행 ID 불일치')
    return record


def run_scope(store, key):
    """Return the scope of one run, from its sealed archive if it has one. An open run is known only to its journal."""
    for source in sorted((store / 'history').glob(f'*/{key}.json')):
        try:
            scope = text(read(source)['scope'])
        except (OSError, ValueError, KeyError, TypeError):
            continue  # The journal may still name the scope whose inspection then reports this damage.
        if source.parent.name == digest(scope):
            return scope
    return load(store / (key + '.json'))['plan']['scope']


def _paths(store, scope):
    folder = store / 'history' / digest(scope)
    index = folder.with_name(folder.name + '.json')
    if folder.resolve() != folder or index.resolve() != index:
        raise ValueError('이력 경로는 실행 저장소 안에 있어야 합니다.')
    return folder, index


def _verdicts(record):
    """One row per test. Later runs only ask how each test ended, and judge gives the same answer for that row."""
    rows = []
    for test, seen in group_observations(record).items():
        tree = seen[-1].get('tree')
        first = next(row for row in seen if row.get('tree') == tree)
        rows.append(dict(first, test=test, status=judge(seen)))
    return rows


def _archived(path, scope):
    """Return (record, seal) of one verified archive."""
    item = read(path)
    version = item.get('version') if isinstance(item, dict) else None
    if type(version) is not int or version not in (1, 2, 3, VERSION):
        raise ValueError(f'{path}: 이력 형식이 다릅니다. 작성한 버전의 도구로 확인하세요.')
    seal, summary = item.pop('digest'), item['summary']
    if (path.resolve() != path or item['id'] != path.stem or item['scope'] != scope or summary['id'] != item['id']
            or seal != digest(summary if version == 1 else item)):
        raise ValueError(f'{path}: 이력 요약의 범위·ID·내용 불일치')
    complete = item['complete'] is True
    attested = summary.get('attestations', {}) if complete and version > 1 else {}
    # Old journals pooled product and rejected trial observations. Do not carry a trial pass forward.
    observations = _verdicts(summary) if version > 2 else []
    return dict(summary, complete=complete, attestations=attested, observations=observations), seal


def _header(record, seal):
    """What a view over every closed run needs without opening the archives. None was never recorded."""
    facts = record.get('operations') or {}

    def count(rows, key):
        return None if rows is None else {value: [row[key] for row in rows].count(value)
                                          for value in sorted({row[key] for row in rows})}

    return dict(
        seal=seal, **{key: record[key] for key in ('started', 'elapsed_ms', 'command_ms', 'complete')},
        purpose=facts.get('purpose'), decisions=count(facts.get('changes'), 'decision'),
        incidents=count(facts.get('incidents'), 'outcome'),
        **{key: facts.get(key) for key in ('interruptions', 'resumes', 'commands')})


def _headers(index):
    """Map every listed run to its header. A run listed by an older index has only what its retained record tells."""
    retained = {record['id']: record for record in [*index['records'], *([index['last']] if index['last'] else [])]}
    return {name: row if 'started' in row else _header(retained.get(name) or dict.fromkeys(HEADER), row['seal'])
            for name, row in index['runs'].items()}


def purpose(record):
    return (record.get('operations') or {}).get('purpose') or 'unknown'


def cohort(records, plan):
    target = plan.get('purpose') or 'unknown'
    return [row for row in records if purpose(row) == target]


def _compact(records):
    """One purpose must never supersede the other purpose's open work or last confirmed baseline."""
    groups = {}
    for record in records:
        groups.setdefault(purpose(record), []).append(record)
    if len(groups) <= 1:
        return _retain(records)
    retained = {row['id']: row for group in groups.values() for row in _retain(group)}
    return [retained[r['id']] for r in records if r['id'] in retained]


def _retain(records):
    if not records:
        return []
    recent = {record['id'] for record in records[-RECENT:]}
    confirmed = {record['environment']: record['id'] for record in records if record['complete']}
    whole = recent | set(confirmed.values())
    tested, measured, held, defects = {}, {}, {}, {}
    for record in records:
        run, environment = record['id'], record['environment']
        for row in record['observations']:
            tested[environment, row['test']] = run
        for row in record['measurements']:
            if row['accepted']:
                measured[environment, row['id']] = run
        for row in record['candidates']:
            since, before = held.pop(row['id'], (run, None))
            if before and before['fingerprint'] == row['fingerprint'] and row['status'] != 'done':
                # One row stands for the whole deferral: its first run, its latest reason and how often it recurred.
                reason = (row if row['status'] == 'defer' else before)['reason']
                held[row['id']] = since, before | row | dict(
                    status='defer', reason=reason, repeats=before.get('repeats', 0) + 1)
            elif row['status'] == 'defer':
                held[row['id']] = run, row
        for row in record['defects']:
            events = defects.setdefault(row['id'], [])
            # Of identical rows in a sequence, the first dates the event and the last dates its latest confirmation.
            if len(events) > 1 and events[-1][1] == events[-2][1] == row:
                events.pop()
            events.append((run, row))

    durable = {}
    for run, row in held.values():
        durable.setdefault((run, 'candidates'), []).append(row)
    for events in defects.values():
        for run, row in events:
            durable.setdefault((run, 'defects'), []).append(row)
    kept = []
    for record in records:
        run, environment = record['id'], record['environment']
        rows = dict(
            candidates=durable.get((run, 'candidates'), []), defects=durable.get((run, 'defects'), []),
            observations=[row for row in record['observations']
                          if run in recent and row['status'] == 'flaky'
                          or tested[environment, row['test']] == run and (run in recent or row['status'] in PROBLEMS)],
            measurements=[row for row in record['measurements']
                          if row['accepted'] and (run in recent or measured[environment, row['id']] == run)])
        if run in whole:
            kept.append(record | rows)
        elif any(rows.values()):
            kept.append({key: record[key] for key in HEADER} | dict(
                coverage=[], attestations={}, operations={'purpose': purpose(record)}) | rows)
    return kept


def _read_index(path, scope=None):
    """Return the index of this scope, or of whichever scope the file names. An unusable file gives an empty one."""
    try:
        index = read(path)
    except (FileNotFoundError, ValueError):
        index = None
    if (isinstance(index, dict) and index.pop('digest', None) == digest(index)
            and index['version'] in (2, 3, INDEX) and scope in (None, index['scope'])):
        if index['version'] != INDEX:
            # Older indexes could let an exercise evict an operational record. Rebuild from sealed archives.
            if index['version'] == 2:
                index['runs'] = {name: dict(seal=seal) for name, seal in index['runs'].items()}
            index.update(version=INDEX, refold=True)
        return index
    return dict(version=INDEX, scope=scope, runs={}, records=[], last=None)


def _save_index(path, index):
    write(path, dict(index, digest=digest(index)))


def _fold(store, scope, current):
    """Return (index, changed) covering every closed run except `current`, reading only archives it does not list."""
    folder, path = _paths(store, scope)
    index = _read_index(path, scope)
    runs, last = index['runs'], index['last']
    # `last` stays apart from the folded records so that a run closed again after a crash can be taken back out.
    if last and last['id'] == current:
        del runs[current]
        last = index['last'] = None
    names = {source.stem for source in folder.glob('*.json')} - {current}

    def collect(ids):
        return sorted((_archived(folder / (name + '.json'), scope) for name in ids),
                      key=lambda item: (item[0]['started'], item[0]['id']))

    def check(items):
        if changed := [record['id'] for record, seal in items if runs.get(record['id'], dict(seal=seal))['seal'] != seal]:
            raise ValueError(f'집계한 뒤 이력 원본이 바뀌었습니다: {changed}')

    bare = {name for name, row in runs.items() if 'started' not in row}
    if bare:
        older = collect(bare & names)
        check(older)
        # A listed run whose archive is gone keeps its seal and its retained record; its loss stays visible.
        index['runs'] = runs = _headers(index) | {record['id']: _header(record, seal) for record, seal in older}
    added = collect(names - runs.keys())
    known = [*index['records'], *([last] if last else [])]
    rebuild = index.pop('refold', False)
    if rebuild:
        missing = runs.keys() - names - {current}
        lost = {r['id']: r for r in known if r['id'] in missing}
        if missing - lost.keys() or any('conditions' not in r and runs[r['id']].get('purpose') for r in lost.values()):
            raise ValueError('목적별 이력을 복원할 종료 원본이 없습니다: ' + ', '.join(sorted(missing)))
        added = collect(names)
        check(added)
        known = list(lost.values())
    elif current in runs or added and known and added[0][0]['started'] < known[-1]['started']:
        # A run that belongs before folded ones changes what they superseded: start over from the archives.
        if missing := sorted(runs.keys() - names - {current}):
            raise ValueError(f'이력을 다시 집계할 원본이 없습니다: {missing}')
        added, known = collect(names), []
        check(added)
        runs.clear()
    if added or rebuild and known:
        known += [record for record, _ in added]
        if rebuild:
            known.sort(key=lambda r: (r['started'], r['id']))
        runs.update((record['id'], _header(record, seal)) for record, seal in added)
        index.update(records=_compact(known[:-1]), last=known[-1])
    return index, bool(added or bare or rebuild)


def history(store, scope, current):
    """Return the retained records from oldest to newest. Caller holds the worktree lock."""
    index, changed = _fold(store, scope, current)
    if changed:
        _save_index(_paths(store, scope)[1], index)
    return [*index['records'], *([index['last']] if index['last'] else [])]


def archive(store, state):
    scope = state['plan']['scope']
    folder, path = _paths(store, scope)
    source = folder / (state['id'] + '.json')
    if source.exists():
        # Unlist the run before replacing its archive; a crash must not leave the index describing the old one.
        _save_index(path, _fold(store, scope, state['id'])[0])
    item = dict(version=VERSION, id=state['id'], scope=scope, complete=state['complete'], summary=state['summary'])
    write(source, dict(item, digest=digest(item)))
    history(store, scope, None)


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


def _basis(state, change, files):
    """Identify an attempt by what it would change and check, whatever it is called or how it is worded."""
    plan = state['plan']
    suites = plan['suites']
    replays = change.get('replays', {})
    inputs = set(change['files'])
    if replays:
        inputs.update(command_files((row['command'] for row in replays.values()), files))
        if helpers := plan.get('verification'):
            inputs.update(path for path in files if any(covers(entry, path) for entry in helpers))
    return digest(dict(
        goal=change['goal'], files={path: files.get(path) for path in inputs},
        removed=sorted(change.get('reductions', {})), observed=sorted(change.get('add', {})),
        replays={test: (files.get(row['input']), row['command']) for test, row in replays.items()},
        suites={name: suites[name] for name in change.get('suites', suites)},
        conditions=state['plan']['conditions'], machine=state['machine']))


def select_candidate(state, change, base):
    """`base` maps each path of the tree under change to its hash, as snapshot returns it."""
    name = change.get('candidate', change['id'])
    basis = _basis(state, change, base)
    held = {row['id']: row for row in state['analysis']['deferrals']}
    own = held.pop(name, None)
    row = next((r for r in state['candidates']
                if r['id'] == name and not r['fingerprint'].startswith('auto:')), None)
    if row is None:
        # Experiments without a manual priority estimate still acquire a stable deferral key.
        if own and not own['fingerprint'].startswith(AUTO):
            raise ValueError(f'{name}: 직접 기록했거나 이전 형식으로 남긴 보류 지문에는 새 근거가 필요합니다.')
        kind = {'repair': 'failure', 'coverage': 'gap'}.get(change['goal'], 'cost')
        row = dict(id=name, kind=kind, status='open', reason=change['change'], fingerprint=AUTO + basis)
    if row['status'] != 'open' or (own and own['fingerprint'] == row['fingerprint']):
        raise ValueError(f'{name}: 같은 조건에서 보류한 후보입니다. 새 입력·원인 근거부터 기록하세요.')
    if twin := next((r['id'] for r in held.values()
                     if r.get('basis') == basis or r['fingerprint'] == AUTO + basis), None):
        raise ValueError(f'{name}: {twin}에서 같은 파일·검사·조건으로 보류했습니다. '
                         f'새 근거를 후보 ID {twin}에 기록하고 candidate로 지정하세요.')
    if any(item['candidate']['id'] == name and item['decision'] == 'keep' for item in state['changes']):
        raise ValueError(f'{name}: 이미 채택한 후보입니다.')
    if 'tests' not in row:
        identified = set(change.get('replays', {})) | set(change.get('reductions', {}))
        identified.update(test for tests in change.get('add', {}).values() for test in tests)
        if identified:
            row = dict(row, tests=sorted(identified))
    return dict(row, basis=basis)


def update_notes(state, notes):
    allowed = {'candidates', 'defects', 'incidents', 'realized', 'agent_cost'}
    if not isinstance(notes, dict) or not notes or notes.keys() - allowed:
        raise ValueError('수동 기록은 후보·결함과 별도 운영 근거에만 허용됩니다.')
    changes = {}
    for field, rows in notes.items():
        if field == 'agent_cost':
            if (field in state or not isinstance(rows, dict) or rows.keys() != {'amount_micros', 'currency', 'evidence'}
                    or type(rows['amount_micros']) is not int or rows['amount_micros'] < 0
                    or not re.fullmatch('[A-Z]{3}', text(rows['currency']))):
                raise ValueError('실행별 에이전트 비용은 통화와 청구 근거를 붙여 한 번만 기록합니다.')
            text(rows['evidence'])
            changes[field] = rows
            continue
        if field == 'realized':
            required, period = {'saved_ms', 'evidence'}, {'start', 'end'}
            if (field in state or not isinstance(rows, dict)
                    or not (rows.keys() == required
                            or required | period | {'changes'} <= rows.keys() <= required | period | {'deployed', 'changes'})
                    or type(rows['saved_ms']) is not int):
                raise ValueError('실제 절감량은 독립된 근거와 함께 한 번만 기록합니다. '
                                 '기간을 명시하면 start·end·changes가 모두 필요하며 deployed는 선택입니다.')
            text(rows['evidence'])
            if 'start' in rows:
                start, end = (datetime.fromisoformat(text(rows[key])) for key in ('start', 'end'))
                if not (start.tzinfo and end.tzinfo and start < end <= datetime.fromisoformat(state['started'])):
                    raise ValueError('절감 기간은 시간대가 있고 이번 실행 전에 끝난 구간이어야 합니다.')
                if 'deployed' in rows:
                    deployed = datetime.fromisoformat(text(rows['deployed']))
                    if not deployed.tzinfo or deployed > start:
                        raise ValueError('실제 반영 시각은 시간대가 있고 절감 기간의 시작보다 늦지 않아야 합니다.')
                if 'changes' in rows:
                    keys = ids(rows['changes'])
                    if not keys or any(key.count('/') != 1 for key in keys):
                        raise ValueError('절감을 귀속할 실행 ID/변경 ID를 지정하세요.')
                    for key in keys:
                        for part in key.split('/'):
                            identifier(part)
            changes[field] = rows
            continue
        if field == 'incidents':
            existing = state.get(field, [])
            if not isinstance(rows, list) or not rows:
                raise ValueError('확인한 운영 사건과 근거를 지정하세요.')
            for incident in rows:
                if (not isinstance(incident, dict) or incident.keys() != {'id', 'outcome', 'evidence'}
                        or incident['outcome'] not in ('detected', 'missed', 'reduction_regression')):
                    raise ValueError('운영 사건별 검출·미검출·축소 후 회귀와 근거가 필요합니다.')
                text(incident['evidence'])
            ids([item['id'] for item in existing + rows])
            changes[field] = existing + rows
            continue
        keys = {identifier(row['id']) if field == 'candidates' else text(row['id']) for row in rows}
        if len(keys) != len(rows):
            raise ValueError(f'{field}: 중복 ID')
        if field == 'candidates':
            for row in rows:
                if 'tests' in row:
                    for test in ids(row['tests']):
                        layer(state['plan'], test)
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
                if old and old.get('replay'):
                    if old['repro'] != defect['repro']:
                        raise ValueError('기존 결함의 재현 입력을 교체할 수 없습니다.')
                    defect.setdefault('replay', old['replay'])
                if status == 'verified_in_trial':
                    if old and old['repro'] != defect['repro']:
                        raise ValueError(f"{defect['id']}: 기록한 반례와 다른 재현으로 수정을 확인할 수 없습니다.")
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
