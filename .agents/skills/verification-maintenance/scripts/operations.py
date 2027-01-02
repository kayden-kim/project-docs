"""Report the storage, evidence and outcomes of one scope's maintenance runs. Nothing here writes, locks or deletes.

Outcomes come only from sealed archives. Journals and report folders add their size and whether they still match the
hashes pinned when the run closed. None means that something was never recorded or measured; 0 means measured as zero.
"""

import os
from pathlib import Path
import stat
from datetime import datetime, timezone

from comparison import cell
from continuity import records
from evidence import checksum, digest, read
from ledger import VERSION, _archived, _paths, _read_index
from portfolio import PROBLEMS, estimate_savings, rank_candidates, table
from runtime import _linked


STORE = '.work/verification-maintenance'
REPORTS = '.work/reports/verification-maintenance'
UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)
STATUS = {'complete': '완료', 'incomplete': '미완료 종료', 'active': '진행 중', 'unsealed': '종료 이력 없음',
          'abandoned': '손상·중단으로 종료', 'unknown': '종료 기록 확인 불가'}
EVIDENCE = {'verified': '일치', 'missing': '없음', 'corrupt': '손상', 'unsupported': '다른 버전',
            'unverified': '대조 불가', 'active': '진행 중'}
PARTS = {'history': '종료 요약', 'journal': '저널', 'report': '보고서'}
REASONS = {'active': '진행 중', 'unsealed': '종료 이력에 없음', 'damaged': '손상 원인 미확인', 'defect': '미해결 결함',
           'failure': '해소되지 않은 실패', 'deferral': '보류 중인 후보', 'attestation': '이어 쓰는 직접 확인 근거',
           'reference': '환경별 마지막 완료 기준'}
DECISIONS = {'deployed': '최종 반영', 'unconfirmed': '채택 후보였으나 최종 미확인', 'rejected': '기각', 'deferred': '보류'}


def metrics(state):
    """Facts for the sealed summary that it holds nowhere else. Rates are derived on reading, not stored."""
    limits = dict(remaining_ms=None, reserve_ms=None)
    if 'deadline' in state:
        remaining = state['deadline'] - datetime.fromisoformat(state['updated']).timestamp()
        limits = dict(remaining_ms=round(remaining * 1000), reserve_ms=state['reserve'] * 1000)
    return dict(
        limits,
        changes=[dict(id=row['change']['id'], candidate=row['candidate']['id'], decision=row['decision'],
                      reductions=sorted(row['change'].get('reductions', {}))) for row in state['changes']],
        resumes=state.get('resumes', 0), interruptions=state.get('interruptions', 0),
        incidents=state.get('incidents', []), realized=state.get('realized'))


def _entries(folder):
    """Yield (path, lstat) of each entry, or nothing when the folder is absent."""
    try:
        with os.scandir(folder) as found:
            entries = sorted(found, key=lambda entry: entry.name)
    except FileNotFoundError:
        return
    for entry in entries:
        try:
            yield Path(entry.path), entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue  # An active run removes its own markers and temporary files.


def _json_files(folder):
    return {path.stem: info for path, info in _entries(folder)
            if path.suffix == '.json' and not (stat.S_ISDIR(info.st_mode) and not _linked(info))}


def _measure(folder):
    """Return the bytes of regular files below folder and the links in it, which are neither followed nor counted."""
    size, links, pending = 0, [], [folder]
    while pending:
        for path, info in _entries(pending.pop()):
            if _linked(info):
                links.append(path.relative_to(folder).as_posix())
            elif stat.S_ISDIR(info.st_mode):
                pending.append(path)
            else:
                size += info.st_size
    return size, links


def _explain(error):
    return str(error) if isinstance(error, (OSError, ValueError)) else f'기록 구조 불일치: {error!r}'


def _read_journal(path, info):
    """Return the journal's scope as far as it can be read, its state, pinned hashes and status."""
    result = dict(scope=None, state=None, pins=None, status='missing', issue=None)
    if info is None:
        return result
    if _linked(info):
        return result | dict(status='corrupt', issue='저널이 링크여서 읽지 않음')
    try:
        state = read(path)
        result['scope'] = state['plan']['scope']
        if state['version'] != VERSION:
            return result | dict(status='unsupported', issue=f"저널 버전 {state['version']}: 작성한 버전의 도구로 확인")
        if state['id'] != path.stem:
            raise ValueError('저널의 실행 ID 불일치')
        pins = dict(state['outputs'])
        for row in records(state):
            pins.update((f"{row['path']}/{name}", sha) for name, sha in row['files'].items())
        # Without a seal there is nothing to compare the journal itself with.
        return result | dict(state=state, pins=pins, status='unverified')
    except UNREADABLE as error:
        return result | dict(status='corrupt', issue=_explain(error))


def _sealed_by(seal, state, scope):
    """The seal covers the closing summary, which the journal repeats. See ledger.archive."""
    return seal == digest(dict(version=state['version'], id=state['id'], scope=scope, complete=state['complete'],
                               summary=state['summary']))


def _check_report(folder, pins):
    """Compare the folder with the pinned hashes. Return its status and every difference."""
    missing, corrupt = [], []
    for name, sha in pins.items():
        path = folder / name
        if path.resolve() != path:
            corrupt.append(name)
        elif not path.exists():
            missing.append(name)
        else:
            try:
                if checksum(path) != sha:
                    corrupt.append(name)
            except (OSError, ValueError):
                corrupt.append(name)
    issues = [*(f'없음: {name}' for name in sorted(missing)), *(f'기록한 지문과 다름: {name}' for name in sorted(corrupt))]
    return 'corrupt' if corrupt else 'missing' if missing else 'verified', issues


def _dependencies(history):
    """Map each run to the open work and confirmations of later runs that still rest on its evidence."""
    held = {}

    def keep(run, reason, item):
        items = held.setdefault(run, {}).setdefault(reason, [])
        if item not in items:
            items.append(item)

    confirmed, tested, defects = {}, {}, {}
    for record in history:
        if record['complete']:
            confirmed[record['environment']] = record
        for row in record['observations']:
            tested[record['environment'], row['test']] = record['id'], row['status']
        for row in record['defects']:
            defects[row['id']] = row['status']
    deferred = {(row['id'], row['fingerprint']) for row in rank_candidates(history)[1]} if history else set()
    for record in confirmed.values():
        keep(record['id'], 'reference', record['environment'])
        for key, proof in record['attestations'].items():
            keep(proof['run'], 'attestation', key)
    for (_, test), (run, status) in tested.items():
        if status in PROBLEMS:
            keep(run, 'failure', test)
    for record in history:
        for row in record['defects']:
            if defects[row['id']] != 'fixed':
                keep(record['id'], 'defect', row['id'])
        for row in record['candidates']:
            if (row['id'], row['fingerprint']) in deferred:
                keep(record['id'], 'deferral', row['id'])
    return held


def _decisions(operations):
    counts = dict.fromkeys(DECISIONS, 0)
    for record, facts in operations:
        for row in facts['changes']:
            if row['decision'] == 'keep':
                counts['deployed' if record['complete'] else 'unconfirmed'] += 1
            else:
                counts['rejected' if row['decision'] == 'revert' else 'deferred'] += 1
    total = sum(counts.values())
    return dict(total=total, counts=counts, rates={key: count / total if total else None for key, count in counts.items()})


def _repeated(history):
    """Candidates that came back in another run, or were tried more than once in the same run."""
    seen = {}
    for record in history:
        changes = record['operations']['changes'] if 'operations' in record else None
        tried = [row['candidate'] for row in changes or ()]
        rows = {row['id']: row for row in record['candidates']}
        for name in dict.fromkeys([*rows, *tried]):
            item = seen.setdefault(name, dict(id=name, runs=[], conditions=set(), deferred=0, attempts=0))
            item['runs'].append(record['id'])
            if name in rows:
                item['conditions'].add(rows[name]['fingerprint'])
                item['deferred'] += rows[name]['status'] == 'defer'
            # One run without a record makes the whole count unknown.
            item['attempts'] = (None if changes is None or item['attempts'] is None
                                else item['attempts'] + tried.count(name))
    return [item | dict(conditions=len(item['conditions'])) for item in seen.values()
            if len(item['runs']) > 1 or (item['attempts'] or 0) > 1]


def _indicators(history):
    operations = [(record, record['operations']) for record in history if 'operations' in record]
    incidents, reduced, tests = {}, [], 0
    for record, facts in operations:
        for row in facts['incidents']:
            first = incidents.get(row['id'], dict(run=record['id'], earlier_reductions=list(reduced)))
            incidents[row['id']] = row | {key: first[key] for key in ('run', 'earlier_reductions')}
        removed = [test for row in facts['changes'] if row['decision'] == 'keep' for test in row['reductions']]
        if record['complete'] and removed:
            reduced.append(record['id'])
            tests += len(removed)

    def reported(outcome):
        # Silence is not evidence that nothing was detected or missed.
        return [row for row in incidents.values() if row['outcome'] == outcome] or None

    def count(test):
        return sum(1 for record, facts in operations if test(record, facts)) if operations else None

    timed = operations and all(facts['remaining_ms'] is not None for _, facts in operations)
    savings = []
    for record in history:
        estimated = [{key: row[key] for key in ('id', 'saved_ms', 'daily_saved_ms', 'payback_days', 'reason')}
                     for row in estimate_savings(record)]
        realized = record.get('operations', {}).get('realized')
        if estimated or realized:
            savings.append(dict(run=record['id'], estimated=estimated, realized=realized))
    defects = {row['id']: row['status'] for record in history for row in record['defects']}
    detected, missed, regressions = map(reported, ('detected', 'missed', 'reduction_regression'))
    attempts = [item['candidate'] for _, facts in operations for item in facts['changes']]
    repeats = len(attempts) - len(set(attempts))
    # A repeated reference can confirm a value, but cannot resolve conflicting reports by recency.
    realized, conflicts = {}, set()
    for row in savings:
        if result := row['realized']:
            source, saved = result['evidence'], result['saved_ms']
            if realized.setdefault(source, saved) != saved:
                conflicts.add(source)
    return dict(
        sealed=len(history), unrecorded=[record['id'] for record in history if 'operations' not in record],
        decisions=_decisions(operations) if operations else None,
        runs=dict(complete=sum(record['complete'] for record in history),
                  incomplete=sum(not record['complete'] for record in history),
                  interrupted=count(lambda _, facts: facts['interruptions'] > 0),
                  interruptions=sum(facts['interruptions'] for _, facts in operations) if operations else None,
                  resumed=count(lambda _, facts: facts['resumes'] > 0),
                  resumes=sum(facts['resumes'] for _, facts in operations) if operations else None,
                  out_of_time=count(lambda record, facts: not record['complete']
                                    and facts['remaining_ms'] <= facts['reserve_ms']) if timed else None),
        repeated=_repeated(history), repeat_rate=repeats / len(attempts) if attempts else None,
        realized_ms=sum(realized.values()) if realized and not conflicts else None,
        realized_conflicts=sorted(conflicts),
        overdue=count(lambda _, facts: facts['remaining_ms'] < 0) if timed else None,
        defects=dict(registered=len(defects), unresolved=sorted(key for key, status in defects.items() if status != 'fixed'),
                     detected=detected, missed=missed),
        reductions=dict(runs=reduced if operations else None, tests=tests if operations else None,
                        regressions=regressions),
        cost=dict(elapsed_ms=sum(record['elapsed_ms'] for record in history),
                  command_ms=sum(record['command_ms'] for record in history)) if history else None,
        savings=savings)


def _read_archives(folder, files, listed, scope):
    """Return the trusted records from oldest to newest, their seals, and why each other archive is not trusted."""
    found, seals, damaged = [], {}, {}
    for name, info in files.items():
        try:
            if _linked(info):
                raise ValueError('종료 요약이 링크여서 읽지 않음')
            record, seal = _archived(folder / (name + '.json'), scope)
            if listed.get(name, seal) != seal:
                raise ValueError('색인에 집계한 뒤 종료 요약이 바뀜')
        except UNREADABLE as error:
            damaged[name] = _explain(error)
        else:
            found.append(record)
            seals[name] = seal
    return sorted(found, key=lambda record: (record['started'], record['id'])), seals, damaged


def _active_run(path):
    try:
        return None if _linked(os.lstat(path)) else path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return None


def inspect_runs(project, scope):
    """Describe every run of `scope` in this project as JSON-serializable data.

    The caller needs no lock: taking it would create a file. A run that is active meanwhile is listed, not judged.
    """
    project = Path(project).resolve()
    store, reports = project / STORE, project / REPORTS
    folder, index_path = _paths(store, scope)
    if reports.resolve() != reports:
        raise ValueError('보고서 경로는 프로젝트 안에 있어야 합니다.')
    index_bytes = index_path.stat().st_size if index_path.exists() else None
    listed = _read_index(index_path, scope)['runs']
    archives, journals = _json_files(folder), _json_files(store)
    bundles = {path.name: info for path, info in _entries(reports) if _linked(info) or stat.S_ISDIR(info.st_mode)}
    history, seals, damaged = _read_archives(folder, archives, listed, scope)
    lost = sorted(listed.keys() - archives.keys())
    complete = {record['id']: record['complete'] for record in history}
    started = {record['id']: record['started'] for record in history}
    held = _dependencies(history)
    # An archive that cannot be read may hold a defect, a deferral or a confirmation that rests on any other run.
    certain = not damaged and not lost
    active = _active_run(store / 'active')

    runs, unidentified = [], []
    for name in sorted(archives.keys() | journals.keys() | bundles.keys() | set(lost)):
        known = name in archives or name in lost
        journal = _read_journal(store / (name + '.json'), journals.get(name))
        if journal['scope'] != scope and not known and journal['scope'] is not None:
            continue
        info = bundles.get(name)
        size, links = (None, []) if info is None else (None, ['.']) if _linked(info) else _measure(reports / name)
        sizes = dict(history=archives[name].st_size if name in archives else None,
                     journal=journals[name].st_size if name in journals else None, report=size)
        total = sum(value or 0 for value in sizes.values())
        if journal['scope'] is None and not known:
            reason = journal['issue'] or '저널이 없어 범위를 확인할 수 없음'
            unidentified.append(dict(id=name, active=name == active, bytes=sizes | dict(total=total), reason=reason))
            continue

        state, issues = journal['state'], [f'링크를 따라가지 않음: {link}' for link in links]
        evidence = dict(history='verified' if name in seals else 'corrupt' if name in damaged else 'missing',
                        journal=journal['status'], report='unverified')
        if name == active:
            evidence.update(journal='active', report='active')
            if not known:
                evidence['history'] = 'active'  # Not sealed yet, which is no fault.
        else:
            if journal['issue']:
                issues.append(journal['issue'])
            if journal['scope'] not in (None, scope) or state and name in seals and not _sealed_by(seals[name], state, scope):
                evidence['journal'] = 'corrupt'
                issues.append('저널이 종료 요약의 범위·내용과 다름')
            elif state and name in seals:
                evidence['journal'] = 'verified'
            if info is None:
                evidence['report'] = 'missing'
            elif links:
                evidence['report'] = 'corrupt'
            elif state and evidence['journal'] != 'corrupt':
                evidence['report'], differences = _check_report(reports / name, journal['pins'])
                issues += differences
        if name in damaged:
            issues.append(damaged[name])

        if name == active:
            status = 'active'
        elif name in seals:
            status = 'complete' if complete[name] else 'incomplete'
        elif known:
            status = 'unknown'
        else:
            status = 'abandoned' if os.path.lexists(reports / name / 'interrupted.md') else 'unsealed'
        preserve = dict(held.get(name, {}))
        if name == active:
            preserve['active'] = []
        elif name not in archives:
            preserve['unsealed'] = []
        if 'corrupt' in evidence.values():
            preserve['damaged'] = [PARTS[part] for part, value in evidence.items() if value == 'corrupt']
        intact = all(value == 'verified' for value in evidence.values())
        runs.append(dict(id=name, status=status, started=started.get(name) or (state or {}).get('started'),
                         bytes=sizes | dict(total=total), evidence=evidence, issues=issues, preserve=preserve,
                         compressible=False if preserve or not intact else True if certain else None))
    runs.sort(key=lambda row: (row['started'] or '', row['id']))

    index = dict(bytes=index_bytes, unlisted=sorted(seals.keys() - listed.keys()), lost=lost, status=(
        'missing' if index_bytes is None else 'unusable' if not listed and archives
        else 'stale' if lost or damaged.keys() & listed.keys() or seals.keys() - listed.keys() else 'current'))
    totals = {part: sum(row['bytes'][part] or 0 for row in runs) for part in PARTS}
    totals.update(index=index_bytes or 0, total=sum(totals.values()) + (index_bytes or 0))
    unavailable = {run: reasons for run, reasons in held.items() if run not in seals}
    monthly = {}
    for row in runs:
        started_at = row['started']
        month = datetime.fromisoformat(started_at).astimezone(timezone.utc).strftime('%Y-%m') if started_at else '미확인'
        monthly[month] = monthly.get(month, 0) + row['bytes']['total']
    return dict(scope=scope, runs=runs, totals=totals, monthly=monthly, index=index, unidentified=unidentified,
                indicators=_indicators(history), warnings=_warnings(runs, index, damaged, unidentified, unavailable))


def _warnings(runs, index, damaged, unidentified, unavailable):
    warnings = []
    if damaged or index['lost']:
        names = ', '.join(sorted([*damaged, *index['lost']]))
        warnings.append(f'종료 요약이 없거나 손상됨: {names}. 이 기록의 결함·보류·확인 근거를 알 수 없어 '
                        '다른 실행의 압축 가능 여부도 확정하지 않는다. 운영 지표에도 빠져 있다.')
    if index['status'] in ('missing', 'unusable') and runs:
        warnings.append('색인을 읽을 수 없어 종료 요약만으로 집계했다. 삭제된 종료 요약이 있었는지는 확인할 수 없다. '
                        '색인은 여기서 다시 만들지 않는다.')
    for run, reasons in sorted(unavailable.items()):
        items = ', '.join(item for group in reasons.values() for item in group)
        warnings.append(f'{run}: 다른 실행이 근거로 쓰지만 유효한 종료 요약이 없음 ({items})')
    if broken := [row['id'] for row in runs if {'missing', 'corrupt'} & set(row['evidence'].values())]:
        warnings.append(f"근거가 빠졌거나 손상된 실행: {', '.join(broken)}. 남은 자료를 지우기 전에 원인을 확인한다.")
    if kept := [row['id'] for row in runs if row['preserve']]:
        warnings.append(f"보존 이유가 있는 실행: {', '.join(kept)}. 지우면 열린 작업이나 이후 판정의 근거를 잃는다.")
    if unidentified:
        warnings.append('범위를 확인할 수 없는 기록은 다른 범위의 자료일 수 있다. 내용을 확인하기 전에는 지우지 않는다.')
    warnings += ['history의 종료 요약은 색인을 재구성하는 유일한 원본이다. 압축·이동·삭제 대상이 아니다.',
                 '저널과 보고서 폴더는 함께 보관한다. 한쪽만 남으면 실행 원본을 대조할 수 없다. '
                 '압축본을 풀어 대조하기 전에는 원본을 지우지 않는다.',
                 '이 보고는 읽기 전용이며 아무것도 삭제하거나 압축하지 않았다.']
    return warnings


def _volume(value):
    if value is None:
        return '없음'
    return f'{value:,} B' if value < 1024 else f'{value / 1024:,.1f} KiB' if value < 1 << 20 else f'{value / (1 << 20):,.1f} MiB'


def _number(value, unit=''):
    return '미확인' if value is None else f'{value:,}{unit}'


def _listed(items, limit=3):
    return ', '.join(map(cell, items[:limit])) + (f' 외 {len(items) - limit}개' if len(items) > limit else '')


def _storage_lines(data):
    totals = data['totals']
    lines = ['## 저장 공간과 근거 상태', '',
             f"합계 {_volume(totals['total'])} · " + ' · '.join(f'{label} {_volume(totals[part])}' for part, label in PARTS.items())
             + f" · 색인 {_volume(data['index']['bytes'])}", '']
    if data['runs']:
        lines += ['시작 월별 보관량(UTC, 공통 색인 제외): ' +
                  ' · '.join(f'{month} {_volume(size)}' for month, size in data['monthly'].items()), '']
        rows = []
        for row in data['runs']:
            reasons = [REASONS[reason] + (f' ({_listed(items)})' if items else '') for reason, items in row['preserve'].items()]
            allowed = {True: '가능', False: '제외', None: '판단 불가'}[row['compressible']]
            rows.append([cell(row['id']), STATUS[row['status']], *(_volume(row['bytes'][part]) for part in PARTS),
                         ' · '.join(f"{label} {EVIDENCE[row['evidence'][part]]}" for part, label in PARTS.items()),
                         ' · '.join(reasons) or '없음', allowed])
        lines += table(['실행', '상태', *PARTS.values(), '근거 대조', '보존 이유', '오프라인 압축'], rows)
        ready = [row for row in data['runs'] if row['compressible']]
        size = sum(row['bytes']['journal'] + row['bytes']['report'] for row in ready)
        lines += ['', f'오프라인 압축 후보: {len(ready)}개, 저널과 보고서 {_volume(size)} (압축 전 크기). '
                  '종료 요약·저널·보고서가 모두 일치하고 다른 기록이 기대지 않는 실행만 포함한다.']
        lines += [f"- {cell(row['id'])}: {_listed(row['issues'], 5)}" for row in data['runs'] if row['issues']]
    else:
        lines.append('이 범위의 실행 기록이 없다.')
    if data['unidentified']:
        lines += ['', '### 범위를 확인할 수 없는 기록 (합계에서 제외)', '',
                  *(f"- {cell(row['id'])}: {_volume(row['bytes']['total'])} · {cell(row['reason'])}"
                    + (' · 현재 진행 중으로 표시됨' if row['active'] else '') for row in data['unidentified'])]
    return lines


def _incident_lines(label, rows):
    if rows is None:
        return [f'- {label}: 미확인 (명시한 근거 없음)']
    return [f'- {label}: {len(rows)}건', *(f"  - {cell(row['id'])} · {cell(row['run'])} · {cell(row['evidence'])}" for row in rows)]


def _indicator_lines(found):
    lines = ['## 운영 지표', '', f"종료한 실행 {found['sealed']}회 기준이며 진행 중인 실행은 제외한다."]
    if found['unrecorded']:
        lines.append(f"{len(found['unrecorded'])}회는 운영 기록이 없어 판정·중단·재개·사건 집계에서 빠졌다: {_listed(found['unrecorded'])}")
    lines += ['', '### 판정과 진행', '']
    decisions, runs = found['decisions'], found['runs']
    if decisions is None:
        lines.append('- 변경 판정: 미확인')
    else:
        lines.append(f"- 변경 판정 {decisions['total']}건: " + ' · '.join(
            f"{label} {decisions['counts'][key]}건" + ('' if decisions['rates'][key] is None else f" ({decisions['rates'][key]:.0%})")
            for key, label in DECISIONS.items()))
    lines += [f"- 완료 {runs['complete']}회 · 미완료 종료 {runs['incomplete']}회",
              f"- 중단이 있었던 실행 {_number(runs['interrupted'], '회')} (중단 {_number(runs['interruptions'], '번')}) · "
              f"재개한 실행 {_number(runs['resumed'], '회')} (재개 {_number(runs['resumes'], '번')})",
              f"- 예비 시간까지 진입해 미완료로 종료: {_number(runs['out_of_time'], '회')} · "
              f"마감 초과: {_number(found['overdue'], '회')}",
              "- 같은 후보 ID의 두 번째 이후 시도 비율: " +
              ('미확인' if found['repeat_rate'] is None else f"{found['repeat_rate']:.1%}")]
    if found['repeated']:
        lines += ['', '반복해서 다룬 후보:', '',
                  *table(['후보', '실행', '서로 다른 조건', '보류한 실행', '시도'],
                         [[cell(row['id']), _listed(row['runs']), str(row['conditions']), str(row['deferred']),
                           _number(row['attempts'])] for row in found['repeated']])]
    else:
        lines.append('- 반복해서 다룬 후보: 기록 없음')

    defects, reductions = found['defects'], found['reductions']
    lines += ['', '### 결함과 축소', '',
              f"- 등록한 결함 {defects['registered']}건 · 미해결 {len(defects['unresolved'])}건"
              + (f" ({_listed(defects['unresolved'])})" if defects['unresolved'] else ''),
              *_incident_lines('실제로 검출한 결함', defects['detected']), *_incident_lines('놓친 결함', defects['missed']),
              f"- 최종 반영한 축소: 검사 {_number(reductions['tests'], '개')}",
              *_incident_lines('축소 뒤 보고한 회귀', reductions['regressions'])]
    if reductions['regressions']:
        lines += [f"  - {cell(row['id'])} 보고 전에 축소를 반영한 실행: {_listed(row['earlier_reductions']) or '기록 없음'}"
                  for row in reductions['regressions']]
        lines.append('  - 시간 순서만 나타낸다. 축소가 원인이라는 뜻은 아니다.')

    cost = found['cost']
    lines += ['', '### 비용과 절감', '',
              f"- 유지보수 전체 경과 {_number(cost and cost['elapsed_ms'], ' ms')} · "
              f"그중 명령 {_number(cost and cost['command_ms'], ' ms')}",
              f"- 기록된 누적 실측 절감 {_number(found['realized_ms'], ' ms')} (동일한 근거는 한 번만 포함)"]
    if found['realized_conflicts']:
        lines.append('- 같은 근거에 서로 다른 절감량이 있어 합산 보류: ' + _listed(found['realized_conflicts']))
    if found['savings']:
        rows = []
        for row in found['savings']:
            realized = row['realized']
            estimates = [f"{cell(item['id'])} {_number(item['daily_saved_ms'], ' ms')}" for item in row['estimated']]
            rows.append([cell(row['run']), ' · '.join(estimates) or '미확인',
                         _number(realized and realized['saved_ms'], ' ms'), cell(realized['evidence']) if realized else '없음'])
        lines += ['', *table(['실행', '하루 절감 추정', '별도로 실측한 절감', '실측 근거'], rows), '',
                  '추정은 같은 횟수로 실행한다고 본 하루 값이고, 실측은 근거에 적힌 기간과 범위의 값이다. '
                  '누적 실측에는 서로 겹치지 않는 기간의 근거만 제출한다. 추정은 합산하지 않으며 미확인은 0이 아니다.']
    else:
        lines.append('- 절감: 추정과 실측 모두 미확인')
    return lines


def lines(data):
    """Render the result of inspect_runs as Korean Markdown lines."""
    return [f"# 검증 유지보수 운영 현황: {cell(data['scope'])}", '', *_storage_lines(data), '',
            *_indicator_lines(data['indicators']), '', '## 삭제 전 확인', '',
            *(f'- {cell(warning)}' for warning in data['warnings'])]
