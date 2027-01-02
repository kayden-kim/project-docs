"""Inspect the storage, evidence and outcomes of one scope's maintenance runs. Nothing here writes, locks or deletes.

Outcomes come only from sealed archives. Journals and report folders add their size and whether they still match the
hashes pinned when the run closed. None means that something was never recorded or measured; 0 means measured as zero.

Only the full inspection compares every original, so only it offers anything for offline storage. A limited one reads
every closing summary but checks the originals of the latest runs. A quick one trusts the index and opens no original.
"""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import stat

from continuity import records
from evidence import checksum, digest, now, read
from ledger import RECENT, VERSION, _archived, _paths, _read_index
from portfolio import PROBLEMS, estimate_savings, rank_candidates
from runtime import _linked


STORE = '.work/verification-maintenance'
REPORTS = '.work/reports/verification-maintenance'
UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)
PARTS = {'history': '종료 요약', 'journal': '저널', 'report': '보고서'}
DECISIONS = ('deployed', 'unconfirmed', 'rejected', 'deferred')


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
        incidents=state.get('incidents', []), realized=state.get('realized'), agent_cost=state.get('agent_cost'))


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


def _sealed_elsewhere(store, folder):
    """Names of the runs closed under another scope, so that their journals need not be opened to rule them out."""
    return {name for path, info in _entries(store / 'history')
            if path != folder and stat.S_ISDIR(info.st_mode) and not _linked(info) for name in _json_files(path)}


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


def _closed(record):
    return datetime.fromisoformat(record['started']) + timedelta(milliseconds=record['elapsed_ms'])


def _distinct(rows):
    """Merge rows by source and list the sources that contradict themselves.

    Repeating a source confirms it or adds a missing field. Recency cannot settle two values for the same source.
    """
    found, conflicts = {}, set()
    for row in rows:
        known = found.setdefault(row['evidence'], dict(row))
        for key, value in row.items():
            if known.setdefault(key, value) != value:
                conflicts.add(row['evidence'])
    return found, sorted(conflicts)


def _periods(proofs):
    """Return the measured (start, end, source) periods in order, and the sources whose period overlaps an earlier one."""
    spans = sorted((datetime.fromisoformat(row['start']), datetime.fromisoformat(row['end']), source)
                   for source, row in proofs.items() if 'start' in row)
    overlaps, reached = [], None
    for start, end, source in spans:
        if reached and start < reached:
            overlaps.append(source)
        reached = max(reached or end, end)
    return spans, overlaps


def _net_savings(history, proofs, conflicts, omitted, unpriced):
    """Set the savings measured up to one moment against the whole elapsed time of every run before that moment.

    `unpriced` maps runs without a trusted closing summary to their start, or to None. Every gap leaves the balance
    unknown, because the missing part could turn its sign.
    """
    result = dict(start=None, end=None, saved_ms=None, elapsed_ms=None, net_ms=None, runs=[], later=[], gaps=[])

    def gap(reason, items=()):
        result['gaps'].append(dict(reason=reason, items=list(items)))

    if not proofs:
        gap('실측한 절감 기록이 없음')
        return result
    if undated := [source for source, row in proofs.items() if 'start' not in row]:
        gap('비교 기간을 적지 않은 실측', undated)
        return result
    spans, overlaps = _periods(proofs)
    end = max(stop for _, stop, _ in spans)
    included = [record for record in history if datetime.fromisoformat(record['started']) < end]
    result.update(start=spans[0][0].isoformat(), end=end.isoformat(), runs=[record['id'] for record in included],
                  later=[record['id'] for record in history[len(included):]])
    if conflicts:
        gap('같은 근거에 서로 다른 값이나 기간', conflicts)
    if overlaps:
        gap('기간이 겹치는 실측', overlaps)
    if omitted:
        gap('이번 집계에서 뺀 실행의 비용과 절감', omitted)
    if unknown := [name for name, started in unpriced.items() if not started or datetime.fromisoformat(started) < end]:
        gap('경과를 알 수 없는 실행', unknown)
    if unrecorded := [record['id'] for record in included if 'operations' not in record]:
        gap('운영 기록이 없는 실행', unrecorded)
    if crossing := [record['id'] for record in included if _closed(record) > end]:
        gap('측정 종료 시각에 걸친 실행', crossing)
    # Elapsed times are rounded to a millisecond, so adjacent runs may appear to touch.
    if shared := [after['id'] for before, after in zip(included, included[1:])
                  if _closed(before) - datetime.fromisoformat(after['started']) > timedelta(milliseconds=1)]:
        gap('앞 실행과 경과 시간이 겹치는 실행', shared)
    deployed = [_closed(record) for record in included if record['complete'] and any(
        row['decision'] == 'keep' for row in record.get('operations', {}).get('changes', ()))]
    if deployed:
        reached = min(deployed)
        for start, stop, source in spans:
            if start > reached:
                gap('첫 반영 뒤 절감을 재지 않은 구간', [f'{reached.isoformat()} ~ {start.isoformat()}'])
            reached = max(reached, stop)
    else:
        gap('측정 종료 전에 최종 반영한 변경이 없음')
    if not result['gaps']:
        saved, elapsed = sum(row['saved_ms'] for row in proofs.values()), sum(row['elapsed_ms'] for row in included)
        result.update(saved_ms=saved, elapsed_ms=elapsed, net_ms=saved - elapsed)
    return result


def _agent_costs(history, unpriced):
    """Sum per currency, never across. A run without a record leaves each sum a lower bound."""
    rows = [dict(run=record['id'], **cost) for record in history
            if (cost := record.get('operations', {}).get('agent_cost'))]
    proofs, conflicts = _distinct({key: value for key, value in row.items() if key != 'run'} for row in rows)
    totals = {}
    for row in proofs.values():
        totals[row['currency']] = totals.get(row['currency'], 0) + row['amount_micros']
    priced = {row['run'] for row in rows}
    missing = [*(record['id'] for record in history if record['id'] not in priced), *unpriced]
    return dict(runs=rows, recorded_micros=totals if totals and not conflicts else None, conflicts=conflicts,
                missing=missing, complete=bool(rows) and not missing and not conflicts)


def _indicators(history, known, *, omitted=(), unpriced=None, abandoned=None, compacted=False):
    """Describe the runs in `history`. Defects follow every run in `known`, since an old one may still be open.

    `abandoned` is None when nobody looked for such runs. `compacted` says that the index dropped candidate rows.
    """
    unpriced = unpriced or {}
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
    defects = {row['id']: row['status'] for record in known for row in record['defects']}
    detected, missed, regressions = map(reported, ('detected', 'missed', 'reduction_regression'))
    attempts = [item['candidate'] for _, facts in operations for item in facts['changes']]
    repeats = len(attempts) - len(set(attempts))
    realized, conflicts = _distinct(row['realized'] for row in savings if row['realized'])
    overlaps = _periods(realized)[1]
    resumed = [record for record, facts in operations if facts['resumes']]
    recovered = sum(record['complete'] for record in resumed)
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
        recovery=dict(completed=recovered if operations else None, rate=recovered / len(resumed) if resumed else None,
                      closed_without_resume=[record['id'] for record, facts in operations
                                             if facts['interruptions'] and not facts['resumes']] if operations else None,
                      abandoned=abandoned),
        repeated=None if compacted else _repeated(history), repeat_rate=repeats / len(attempts) if attempts else None,
        realized_ms=sum(row['saved_ms'] for row in realized.values()) if realized and not conflicts and not overlaps else None,
        realized_conflicts=conflicts, realized_overlaps=overlaps,
        net=_net_savings(history, realized, conflicts, omitted, unpriced), agent_cost=_agent_costs(history, unpriced),
        overdue=count(lambda _, facts: facts['remaining_ms'] < 0) if timed else None,
        defects=dict(registered=len(defects), unresolved=sorted(key for key, status in defects.items() if status != 'fixed'),
                     detected=detected, missed=missed,
                     # Without a report of each kind, the other kind may simply have gone unreported.
                     detection_rate=len(detected) / (len(detected) + len(missed)) if detected and missed else None),
        reductions=dict(runs=reduced if operations else None, tests=tests if operations else None,
                        regressions=regressions),
        cost=dict(elapsed_ms=sum(record['elapsed_ms'] for record in history),
                  command_ms=sum(record['command_ms'] for record in history),
                  rejected_ms=sum(record['cost']['commands'].get(bucket, 0) for record in history
                                  for bucket in ('revert', 'defer'))
                  if all('commands' in record.get('cost', {}) for record in history) else None) if history else None,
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


def _growth(runs):
    """Growth between the first and the last run that left originals. An active run is still growing."""
    runs = [row for row in runs if row['status'] != 'active']
    dated = [row for row in runs if row['started']]
    # A run that never closed has no closing summary to miss. Lost or altered originals hide what was once stored.
    unmeasured = [row['id'] for row in runs if not row['started'] or row['status'] == 'unknown'
                  or {'missing', 'corrupt'} & {row['evidence']['journal'], row['evidence']['report']}]
    result = dict(start=None, end=None, added_bytes=None, daily_bytes=None, empty_months=[], unmeasured=unmeasured)
    if not dated:
        return result
    first, last = (datetime.fromisoformat(dated[at]['started']).astimezone(timezone.utc) for at in (0, -1))
    used = {_month(row['started']) for row in dated}
    months = (divmod(at, 12) for at in range(first.year * 12 + first.month - 1, last.year * 12 + last.month))
    result.update(start=first.isoformat(), end=last.isoformat(),
                  empty_months=[name for year, month in months if (name := f'{year:04}-{month + 1:02}') not in used])
    if len(dated) > 1 and not unmeasured:
        added, days = sum(row['bytes']['total'] for row in dated[1:]), (last - first) / timedelta(days=1)
        # Less than a day of records says nothing about a daily rate.
        result.update(added_bytes=added, daily_bytes=round(added / days) if days >= 1 else None)
    return result


def _month(started):
    return datetime.fromisoformat(started).astimezone(timezone.utc).strftime('%Y-%m') if started else '미확인'


def _index_state(size, listed, archives, seals, damaged, lost):
    return dict(bytes=size, unlisted=sorted(seals.keys() - listed.keys()), lost=lost, status=(
        'missing' if size is None else 'unusable' if not listed and archives
        else 'stale' if lost or damaged.keys() & listed.keys() or seals.keys() - listed.keys() else 'current'))


def _selection(mode, limit, history, closed, included, omitted, undated=()):
    latest = history[-1] if history else None
    return dict(mode=mode, limit=limit, closed=closed, included=included, omitted=sorted(omitted), undated=sorted(undated),
                latest=latest and dict(run=latest['id'], closed=_closed(latest).isoformat()))


def _inspect_index(scope, store, folder, index, size, archives, journals, bundles, active):
    """Summarize the index and the archives it does not list. Archives it lists, journals and reports stay closed."""
    listed = index['runs']
    indexed = [*index['records'], *([index['last']] if index['last'] else [])]
    fresh, seals, damaged = _read_archives(
        folder, {name: info for name, info in archives.items() if name not in listed}, {}, scope)
    known = sorted([*indexed, *fresh], key=lambda record: (record['started'], record['id']))
    # The index keeps the latest RECENT runs and the last one whole; older rows no longer hold their outcomes.
    whole = {record['id'] for record in [*indexed[-RECENT - bool(index['last']):], *fresh]}
    window = [record for record in known if record['id'] in whole]
    lost = sorted(listed.keys() - archives.keys())
    closed = listed.keys() | archives.keys()
    unidentified = []
    for name in sorted((journals.keys() | bundles.keys()) - closed - _sealed_elsewhere(store, folder)):
        size_known = journals[name].st_size if name in journals else None
        unidentified.append(dict(id=name, active=name == active, reason='종료 이력에 없고 저널을 읽지 않아 범위를 확인하지 않음',
                                 bytes=dict(history=None, journal=size_known, report=None, total=None)))
    omitted = listed.keys() - whole
    unpriced = dict.fromkeys([*damaged, *(row['id'] for row in unidentified if not row['active'])])
    warnings = []
    if damaged:
        warnings.append(f"색인에 없는 종료 요약이 손상됨: {', '.join(sorted(damaged))}. 집계에서 빠져 있다.")
    if lost:
        warnings.append(f"색인에는 있으나 종료 요약 파일이 없음: {', '.join(lost)}. 색인에 남은 값만 사용했다.")
    if not listed and archives:
        warnings.append('색인을 읽을 수 없어 종료 요약만으로 집계했다. 삭제된 종료 요약이 있었는지는 확인할 수 없다. '
                        '색인은 여기서 다시 만들지 않는다.')
    warnings += ['색인에 있는 종료 요약의 현재 내용, 저널, 보고서와 실행 원본은 이번에 대조하지 않았다. '
                 '종료 이후의 손상·누락은 미확인이다.', *_partial_warnings()]
    return dict(
        scope=scope, selection=_selection('quick', None, known, len(closed), len(window), omitted),
        runs=None, monthly=None, growth=None, unidentified=unidentified,
        totals=dict(history=sum(info.st_size for info in archives.values()),
                    journal=sum(journals[name].st_size for name in closed if name in journals),
                    report=None, index=size or 0, total=None),
        index=_index_state(size, listed, archives, seals, damaged, lost),
        indicators=_indicators(window, known, omitted=sorted(omitted), unpriced=unpriced, compacted=True),
        warnings=warnings)


def _partial_warnings():
    return ['일부만 확인한 결과다. 보관·압축 여부는 제한 없는 --operations로 모든 원본을 대조한 뒤 판단한다.',
            '이 보고는 읽기 전용이며 아무것도 변경하지 않았다.']


def inspect_runs(project, scope, *, quick=False, limit=None):
    """Describe the runs of `scope` in this project as JSON-serializable data.

    By default every original is compared. `limit` compares those of the latest runs only and reports their outcomes.
    `quick` reports what the index holds, with `runs` set to None because no run was examined.
    The caller needs no lock: taking it would create a file. A run that is active meanwhile is listed, not judged.
    """
    if limit is not None and (quick or type(limit) is not int or limit < 1):
        raise ValueError('빠른 조회와 최근 실행 수 중 하나만 지정하고, 실행 수는 1 이상이어야 합니다.')
    as_of = now()
    project = Path(project).resolve()
    store, reports = project / STORE, project / REPORTS
    folder, index_path = _paths(store, scope)
    if reports.resolve() != reports:
        raise ValueError('보고서 경로는 프로젝트 안에 있어야 합니다.')
    index_bytes = index_path.stat().st_size if index_path.exists() else None
    try:
        index = _read_index(index_path, scope)
    except UNREADABLE:
        index = dict(runs={}, records=[], last=None)
    listed = index['runs']
    archives, journals = _json_files(folder), _json_files(store)
    bundles = {path.name: info for path, info in _entries(reports) if _linked(info) or stat.S_ISDIR(info.st_mode)}
    active = _active_run(store / 'active')
    if quick:
        return dict(as_of=as_of, **_inspect_index(scope, store, folder, index, index_bytes, archives, journals,
                                                  bundles, active))
    history, seals, damaged = _read_archives(folder, archives, listed, scope)
    lost = sorted(listed.keys() - archives.keys())
    complete = {record['id']: record['complete'] for record in history}
    started = {record['id']: record['started'] for record in history}
    held = _dependencies(history)
    # An archive that cannot be read may hold a defect, a deferral or a confirmation that rests on any other run.
    certain = not damaged and not lost and limit is None
    names = archives.keys() | journals.keys() | bundles.keys() | set(lost)
    opened, skipped, undated = {}, set(), set()
    if limit is not None:
        # Only a run without a trusted summary needs its journal opened to learn its scope and start.
        names -= _sealed_elsewhere(store, folder) - archives.keys() - set(lost)
        opened = {name: _read_journal(store / (name + '.json'), journals.get(name)) for name in names - seals.keys()}
        dates = dict(started)
        for name, journal in opened.items():
            if journal['scope'] == scope or name in archives or name in lost:
                if date := (journal['state'] or {}).get('started'):
                    dates[name] = date
                else:
                    undated.add(name)
        recent = sorted(dates, key=lambda name: (dates[name], name))[-limit:]
        skipped = (dates.keys() | undated) - set(recent)

    runs, unidentified = [], []
    for name in sorted(names - skipped):
        known = name in archives or name in lost
        journal = opened.get(name) or _read_journal(store / (name + '.json'), journals.get(name))
        if journal['scope'] != scope and not known and journal['scope'] is not None:
            continue
        info = bundles.get(name)
        examined = known or journal['scope'] is not None or limit is None
        size, links = ((None, []) if info is None or not examined else (None, ['.']) if _linked(info)
                       else _measure(reports / name))
        sizes = dict(history=archives[name].st_size if name in archives else None,
                     journal=journals[name].st_size if name in journals else None, report=size)
        total = sum(value or 0 for value in sizes.values()) if examined else None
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

    index = _index_state(index_bytes, listed, archives, seals, damaged, lost)
    totals = {part: sum(row['bytes'][part] or 0 for row in runs) for part in PARTS}
    totals.update(index=index_bytes or 0, total=sum(totals.values()) + (index_bytes or 0))
    unavailable = {run: reasons for run, reasons in held.items() if run not in seals}
    monthly = {}
    for row in runs:
        month = _month(row['started'])
        monthly[month] = monthly.get(month, 0) + row['bytes']['total']
    unpriced = {row['id']: row['started'] for row in runs if row['status'] in ('unsealed', 'abandoned', 'unknown')}
    unpriced.update((row['id'], None) for row in unidentified if not row['active'])
    window = [record for record in history if record['id'] not in skipped]
    warnings = _warnings(runs, index, damaged, unidentified, unavailable)
    if undated:
        warnings.append(f"시작 시각을 알 수 없어 최근 실행에서 제외함: {', '.join(sorted(undated))}. 이번에 대조하지 않았다.")
    if limit is None:
        warnings += ['history의 종료 요약은 색인을 재구성하는 유일한 원본이다. 압축·이동·삭제 대상이 아니다.',
                     '저널과 보고서 폴더는 함께 보관한다. 한쪽만 남으면 실행 원본을 대조할 수 없다. '
                     '압축본을 풀어 대조하기 전에는 원본을 지우지 않는다.',
                     '이 보고는 읽기 전용이며 아무것도 삭제하거나 압축하지 않았다.']
    else:
        warnings += _partial_warnings()
    return dict(
        as_of=as_of, scope=scope,
        selection=_selection('full' if limit is None else 'limit', limit, history, len(archives.keys() | set(lost)),
                             len(window), skipped, undated),
        runs=runs, totals=totals, monthly=monthly, growth=_growth(runs), index=index, unidentified=unidentified,
        indicators=_indicators(window, history, omitted=sorted(skipped), unpriced=unpriced,
                               abandoned=[row['id'] for row in runs if row['status'] == 'abandoned']),
        warnings=warnings)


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
    return warnings
