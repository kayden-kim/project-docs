"""Inspect the storage, evidence and outcomes of one scope's maintenance runs. Nothing here writes, locks or deletes.

Outcomes come only from sealed archives. Journals and report folders add their size and whether they still match the
hashes pinned when the run closed. None means that something was never recorded or measured; 0 means measured as zero.

Only the full inspection compares every original, so only it offers anything for offline storage. A limited one opens the
summaries and originals of the latest runs, and a quick one opens no original. Both trust the index for everything else,
and read every closing summary when the index cannot be trusted. `reads` in the result tells what was opened.
What the records show about deployments, savings and weeks is derived in effects.py.
"""

from collections import Counter
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import stat
import time

from continuity import records
from effects import attribute, closed, cohorts, indicators, samples, weekly
from evidence import checksum, digest, now, read
from ledger import RECENT, VERSION, _archived, _header, _headers, _paths, _read_index, purpose
from portfolio import PROBLEMS, rank_candidates
from runtime import _linked


STORE = '.work/verification-maintenance'
REPORTS = '.work/reports/verification-maintenance'
UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)
PARTS = {'history': '종료 요약', 'journal': '저널', 'report': '보고서'}
# Version 3 journals have the same layout, so runs sealed before the upgrade can still be compared with their originals.
JOURNALS = (3, VERSION)
READS = ('index', *PARTS)


class _Reads:
    """Count the files that one inspection opened. Listing folders costs time but opens nothing."""

    def __init__(self):
        self.start = time.perf_counter()
        self.kinds = {kind: dict(files=0, bytes=0, ms=0.0) for kind in READS}

    def call(self, kind, size, function, *args):
        start = time.perf_counter()
        try:
            return function(*args)
        finally:
            row = self.kinds[kind]
            row.update(files=row['files'] + 1, bytes=row['bytes'] + size,
                       ms=row['ms'] + (time.perf_counter() - start) * 1000)

    def result(self):
        kinds = {kind: dict(row, ms=round(row['ms'], 3)) for kind, row in self.kinds.items()}
        return dict(files=sum(row['files'] for row in kinds.values()), bytes=sum(row['bytes'] for row in kinds.values()),
                    elapsed_ms=round((time.perf_counter() - self.start) * 1000, 3), kinds=kinds)


def _spent(row):
    """Return the wall and command time of one change. The wall time is None when nothing recorded its end.

    A change is decided before the next one starts, so these wall times can be added. Without the time of the decision,
    the last command ends the change, and the review after it stays with the shared costs.
    """
    # Proving again that an adopted regression guard still detects its defect is a cost of the change that touched it.
    receipts = [*(run for batch in row['runs'] for run in batch), *row.get('red_runs', ()),
                *(item['run'] for proof in [row, *row.get('rechecks', ())] for item in proof.get('replays', ())),
                *(run for proof in row.get('rechecks', ()) for run in proof['runs'])]
    ends = [row['decided']] if 'decided' in row else [run['ended'] for run in receipts if 'ended' in run]
    wall = None
    if ends and 'started' in row:
        spent = max(map(datetime.fromisoformat, ends)) - datetime.fromisoformat(row['started'])
        wall = max(0, round(spent / timedelta(milliseconds=1)))
    return dict(wall_ms=wall, command_ms=sum(run['elapsed_ms'] for run in receipts))


def _commands(state):
    rows = records(state)
    return dict(total=len(rows), nonzero=sum(bool(row.get('code')) for row in rows),
                interrupted=sum(bool(row.get('interruption')) for row in rows),
                unusable=sum(bool(row.get('error')) and not row.get('interruption') for row in rows))


def metrics(state):
    """Facts for the sealed summary that it holds nowhere else. Rates are derived on reading, not stored."""
    plan = state.get('plan', {})
    limits = dict(remaining_ms=None, reserve_ms=None)
    if 'deadline' in state:
        remaining = state['deadline'] - datetime.fromisoformat(state['updated']).timestamp()
        limits = dict(remaining_ms=round(remaining * 1000), reserve_ms=state['reserve'] * 1000)
    return dict(
        limits, purpose=plan.get('purpose'), scope_name=plan.get('scope_name'), scope_sources=plan.get('scope_sources', []),
        changes=[dict(id=row['change']['id'], candidate=row['candidate']['id'], decision=row['decision'],
                      goal=row['change'].get('goal'), reductions=sorted(row['change'].get('reductions', {})), **_spent(row))
                 for row in state['changes']],
        commands=_commands(state) if 'probes' in state else None,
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


def _read_journal(path, info, reads):
    """Return the journal's scope as far as it can be read, its state, pinned hashes and status."""
    result = dict(scope=None, state=None, pins=None, status='missing', issue=None)
    if info is None:
        return result
    if _linked(info):
        return result | dict(status='corrupt', issue='저널이 링크여서 읽지 않음')
    try:
        state = reads.call('journal', info.st_size, read, path)
        result['scope'] = state['plan']['scope']
        if state['version'] not in JOURNALS:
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


def _check_report(folder, pins, reads):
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
                if reads.call('report', path.stat().st_size, checksum, path) != sha:
                    corrupt.append(name)
            except (OSError, ValueError):
                corrupt.append(name)
    issues = [*(f'없음: {name}' for name in sorted(missing)), *(f'기록한 지문과 다름: {name}' for name in sorted(corrupt))]
    return 'corrupt' if corrupt else 'missing' if missing else 'verified', issues


def _cited(history):
    """Yield (run, reason, item) for the runs whose originals back what the latest records still rely on."""
    for rows in cohorts(history).values():
        confirmed = {record['environment']: record for record in rows if record['complete']}
        guarded = [record for record in rows if 'regression_guards' in record][-1:]
        for record in confirmed.values():
            for key, proof in record['attestations'].items():
                yield proof['run'], 'attestation', key
        for record in [*confirmed.values(), *guarded]:
            for key, guard in record.get('regression_guards', {}).items():
                yield guard['run'], 'guard', key


def _cited_elsewhere(store, index, names, reads):
    """Return what other scopes still rely on among these runs, and the scopes whose index cannot tell."""
    found, unknown, indexes = [], [], _json_files(store / 'history')
    folders = {path.name for path, info in _entries(store / 'history') if stat.S_ISDIR(info.st_mode)}
    for name in sorted((indexes.keys() | folders) - {index.stem}):
        path, info = index.with_name(name + '.json'), indexes.get(name)
        try:
            other = reads.call('index', info.st_size, _read_index, path) if info and not _linked(info) else None
        except UNREADABLE:
            other = None
        if not other or not other['runs'] or _json_files(path.with_suffix('')).keys() - other['runs'].keys():
            unknown.append(name)
            continue
        found += [(run, reason, f"{other['scope']}: {item}") for run, reason, item in _cited(_indexed(other))
                  if run in names]
    return found, unknown


def _dependencies(history, cited=()):
    """Map each run to the open work and confirmations of later runs that still rest on its evidence."""
    held = {}

    def keep(run, reason, item):
        items = held.setdefault(run, {}).setdefault(reason, [])
        if item not in items:
            items.append(item)

    for run, reason, item in [*_cited(history), *cited]:
        keep(run, reason, item)
    # A run of another purpose neither clears a failure nor settles a defect. See ledger._compact.
    for rows in filter(None, cohorts(history).values()):
        confirmed, tested, defects = {}, {}, {}
        for record in rows:
            if record['complete']:
                confirmed[record['environment']] = record
            for row in record['observations']:
                tested[record['environment'], row['test']] = record['id'], row['status']
            for row in record['defects']:
                defects[row['id']] = row['status']
        deferred = {(row['id'], row['fingerprint']) for row in rank_candidates(rows)[1]}
        for record in confirmed.values():
            keep(record['id'], 'reference', record['environment'])
        for (_, test), (run, status) in tested.items():
            if status in PROBLEMS:
                keep(run, 'failure', test)
        for record in rows:
            for row in record['defects']:
                if defects[row['id']] != 'fixed':
                    keep(record['id'], 'defect', row['id'])
            for row in record['candidates']:
                if (row['id'], row['fingerprint']) in deferred:
                    keep(record['id'], 'deferral', row['id'])
    return held


def _indexed(index):
    return [*index['records'], *([index['last']] if index['last'] else [])]


def _whole(index):
    """Names of the runs that the index keeps whole: the last one, and the latest RECENT of each purpose."""
    seen, names = Counter(), set()
    for record in reversed(index['records']):
        # An index from before the split kept the latest runs of all purposes together.
        kind = None if index.get('refold') else purpose(record)
        seen[kind] += 1
        if seen[kind] <= RECENT:
            names.add(record['id'])
    return names | ({index['last']['id']} if index['last'] else set())


def _read_archives(folder, files, listed, scope, reads):
    """Return the trusted records, their seals, and why each other archive is not trusted."""
    found, seals, damaged = [], {}, {}
    for name, info in files.items():
        try:
            if _linked(info):
                raise ValueError('종료 요약이 링크여서 읽지 않음')
            record, seal = reads.call('history', info.st_size, _archived, folder / (name + '.json'), scope)
            if listed.get(name, seal) != seal:
                raise ValueError('색인에 집계한 뒤 종료 요약이 바뀜')
        except UNREADABLE as error:
            damaged[name] = _explain(error)
        else:
            found.append(record)
            seals[name] = seal
    return found, seals, damaged


def _active_run(path):
    try:
        return None if _linked(os.lstat(path)) else path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return None


def _unmeasured(row):
    """Lost or altered originals hide what was once stored. A run that never closed has no closing summary to miss."""
    return row['status'] == 'unknown' or bool({'missing', 'corrupt'} & {row['evidence']['journal'], row['evidence']['report']})


def _growth(runs):
    """Growth between the first and the last run that left originals. An active run is still growing."""
    runs = [row for row in runs if row['status'] != 'active']
    dated = [row for row in runs if row['started']]
    unmeasured = [row['id'] for row in runs if not row['started'] or _unmeasured(row)]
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


def _index_state(size, index, archives, seals, damaged, lost):
    rows = index['runs']
    return dict(bytes=size, unlisted=sorted(seals.keys() - rows.keys()), lost=lost, status=(
        'missing' if size is None else 'unusable' if not rows and archives
        else 'stale' if lost or damaged.keys() & rows.keys() or seals.keys() - rows.keys()
        else 'outdated' if _outdated(index) else 'current'))


def _outdated(index):
    return index.get('refold', False) or any('started' not in row for row in index['runs'].values())


def _selection(mode, limit, known, total, included, omitted, recovery, undated=()):
    latest = known[-1] if known else None
    return dict(mode=mode, limit=limit, closed=total, included=included, omitted=omitted, undated=sorted(undated),
                recovery=recovery, latest=latest and dict(run=latest['id'], closed=closed(latest).isoformat()))


def _ordered(rows):
    return sorted(rows, key=lambda record: (record['started'], record['id']))


def _inspect_index(index, known, found, headers, seals, damaged, lost, size, archives, journals, bundles, elsewhere,
                   active, recovery, as_of):
    """Summarize the index and the summaries just read. Every other summary, journal and report stays closed."""
    # Older rows of the index no longer hold their outcomes.
    whole = _whole(index) | {record['id'] for record in found}
    window = [record for record in known if record['id'] in whole]
    listed = headers.keys() | archives.keys()
    unidentified = []
    for name in sorted((journals.keys() | bundles.keys()) - listed - elsewhere):
        size_known = journals[name].st_size if name in journals else None
        unidentified.append(dict(id=name, active=name == active, reason='종료 이력에 없고 저널을 읽지 않아 범위를 확인하지 않음',
                                 bytes=dict(history=None, journal=size_known, report=None, total=None)))
    omitted = sorted(headers.keys() - whole)
    unpriced = dict.fromkeys([*damaged, *(row['id'] for row in unidentified if not row['active'])])
    credits = attribute(window)
    warnings = []
    if damaged:
        warnings.append(f"색인에 없는 종료 요약이 손상됨: {', '.join(sorted(damaged))}. 집계에서 빠져 있다.")
    if lost:
        warnings.append(f"색인에는 있으나 종료 요약 파일이 없음: {', '.join(lost)}. 색인에 남은 값만 사용했다.")
    if not index['runs'] and archives:
        warnings.append('색인을 읽을 수 없어 종료 요약만으로 집계했다. 삭제된 종료 요약이 있었는지는 확인할 수 없다. '
                        '색인은 여기서 다시 만들지 않는다.')
    warnings += [('' if recovery else '색인에 있는 종료 요약의 현재 내용, ') + '저널, 보고서와 실행 원본은 이번에 대조하지 않았다. '
                 '종료 이후의 손상·누락은 미확인이다.', *_partial_warnings()]
    return dict(
        selection=_selection('quick', None, known, len(listed), len(window), omitted, recovery),
        runs=None, monthly=None, growth=None, unidentified=unidentified, samples=samples(headers, None),
        weekly=weekly(headers, window, known, credits, as_of, mode='quick', omitted=omitted, unpriced=unpriced,
                      compacted=True),
        totals=dict(history=sum(info.st_size for info in archives.values()),
                    journal=sum(journals[name].st_size for name in listed if name in journals),
                    report=None, index=size or 0, total=None),
        index=_index_state(size, index, archives, seals, damaged, lost),
        indicators=indicators(window, known, credits, omitted=omitted, unpriced=unpriced, compacted=True),
        warnings=warnings)


def _partial_warnings():
    return ['일부만 확인한 결과다. 보관·압축 여부는 제한 없는 --operations로 모든 원본을 대조한 뒤 판단한다.',
            '이 보고는 읽기 전용이며 아무것도 변경하지 않았다.']


def _named(known):
    """The display name and the replaced scopes that the latest run declared."""
    facts = next((record['operations'] for record in reversed(known) if 'operations' in record), {})
    return dict(scope_name=facts.get('scope_name'), scope_sources=facts.get('scope_sources', []))


def inspect_runs(project, scope, *, quick=False, limit=None):
    """Describe the runs of `scope` in this project as JSON-serializable data.

    By default every original is compared. `limit` compares those of the latest runs only and reports their outcomes.
    `quick` reports what the index holds, with `runs` set to None because no run was examined.
    `samples` and the times and counts of `weekly` always cover every closed run, whatever the selection.
    The caller needs no lock: taking it would create a file. A run that is active meanwhile is listed, not judged.
    """
    if limit is not None and (quick or type(limit) is not int or limit < 1):
        raise ValueError('빠른 조회와 최근 실행 수 중 하나만 지정하고, 실행 수는 1 이상이어야 합니다.')
    as_of, reads = now(), _Reads()
    project = Path(project).resolve()
    store, reports = project / STORE, project / REPORTS
    folder, index_path = _paths(store, scope)
    if reports.resolve() != reports:
        raise ValueError('보고서 경로는 프로젝트 안에 있어야 합니다.')
    index_bytes = index_path.stat().st_size if index_path.exists() else None
    index = dict(runs={}, records=[], last=None)
    if index_bytes is not None:
        try:
            index = reads.call('index', index_bytes, _read_index, index_path, scope)
        except UNREADABLE:
            pass
    rows = index['runs']
    listed = {name: row['seal'] for name, row in rows.items()}
    archives, journals = _json_files(folder), _json_files(store)
    bundles = {path.name: info for path, info in _entries(reports) if _linked(info) or stat.S_ISDIR(info.st_mode)}
    active = _active_run(store / 'active')
    retained = {record['id']: record for record in _indexed(index)}
    headers, lost = _headers(index), sorted(listed.keys() - archives.keys())
    history, seals, damaged = [], {}, {}

    def open_archives(names):
        chosen = {name: archives[name] for name in sorted(names)}
        found, sealed, broken = _read_archives(folder, chosen, listed, scope, reads)
        history.extend(found)
        seals.update(sealed)
        damaged.update(broken)
        headers.update((record['id'], _header(record, sealed[record['id']])) for record in found)

    open_archives(archives.keys() - listed.keys())
    recovery = None
    if quick or limit is not None:
        # An older run that turned up late may change what the index dropped. See ledger._fold.
        late = history and retained and (min(record['started'] for record in history)
                                         < max(record['started'] for record in retained.values()))
        recovery = ('missing' if index_bytes is None else 'unusable') if archives and not rows else (
            'outdated' if _outdated(index) else 'late' if late else None)
    if recovery or not quick and limit is None:
        open_archives(archives.keys() & listed.keys())

    def combined():
        # The index still holds the open work of a run whose summary is not open, or can no longer be trusted.
        return _ordered([*history, *(record for name, record in retained.items() if name not in seals)])

    elsewhere = _sealed_elsewhere(store, folder) - archives.keys() - set(lost)
    if quick:
        known = combined()
        found = _inspect_index(index, known, history, headers, seals, damaged, lost, index_bytes, archives, journals,
                               bundles, elsewhere, active, recovery, as_of)
        return dict(as_of=as_of, scope=scope, **_named(known), **found, reads=reads.result())

    names = (archives.keys() | journals.keys() | bundles.keys() | set(lost)) - elsewhere
    # Only a run without a header needs its journal opened to learn its scope and start.
    opened = {name: _read_journal(store / (name + '.json'), journals.get(name), reads)
              for name in sorted(names - headers.keys())}
    skipped, undated = set(), set()
    if limit is not None:
        dates = {name: row['started'] for name, row in headers.items()}
        dates.update((name, (journal['state'] or {}).get('started')) for name, journal in opened.items()
                     if journal['scope'] == scope or name in archives)
        undated = {name for name, date in dates.items() if not date}
        recent = sorted(dates.keys() - undated, key=lambda name: (dates[name], name))[-limit:]
        skipped = dates.keys() - set(recent)
        open_archives((set(recent) & archives.keys()) - seals.keys() - damaged.keys())
    history = _ordered(history)
    known_runs = combined()
    complete = {record['id']: record['complete'] for record in history}
    started = {name: row['started'] for name, row in headers.items()}
    cited, unknown_scopes = ([], []) if limit is not None else _cited_elsewhere(store, index_path, archives.keys(), reads)
    held = _dependencies(known_runs, cited)
    # An archive that cannot be read may hold a defect, a deferral or a confirmation that rests on any other run.
    certain = not damaged and not lost and not unknown_scopes and limit is None

    runs, unidentified = [], []
    for name in sorted(names - skipped):
        known = name in archives or name in lost
        journal = opened.get(name) or _read_journal(store / (name + '.json'), journals.get(name), reads)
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
                evidence['report'], differences = _check_report(reports / name, journal['pins'], reads)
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
    unclosed = [dict(id=name, started=(journal['state'] or {}).get('started'),
                     purpose=((journal['state'] or {}).get('plan') or {}).get('purpose') or 'unknown',
                     status='active' if name == active else
                     'abandoned' if os.path.lexists(reports / name / 'interrupted.md') else 'unsealed')
                for name, journal in opened.items() if journal['scope'] == scope and name not in archives]

    index = _index_state(index_bytes, index, archives, seals, damaged, lost)
    totals = {part: sum(row['bytes'][part] or 0 for row in runs) for part in PARTS}
    totals.update(index=index_bytes or 0, total=sum(totals.values()) + (index_bytes or 0))
    trusted = headers.keys() - damaged.keys() - set(lost)
    unavailable = {run: reasons for run, reasons in held.items() if run not in trusted | elsewhere}
    monthly = {}
    for row in runs:
        month = _month(row['started'])
        monthly[month] = monthly.get(month, 0) + row['bytes']['total']
    unpriced = {row['id']: row['started'] for row in runs if row['status'] in ('unsealed', 'abandoned', 'unknown')}
    unpriced.update((row['id'], None) for row in unidentified if not row['active'])
    window = [record for record in history if record['id'] not in skipped]
    mode, omitted, credits = 'full' if limit is None else 'limit', sorted(skipped), attribute(window)
    stored = None if skipped else [(row['started'], None if _unmeasured(row) else row['bytes']['total'])
                                   for row in runs if row['started'] and row['status'] != 'active']
    warnings = _warnings(runs, index, damaged, unidentified, unavailable)
    if foreign := sorted(held.keys() & elsewhere):
        warnings.append(f"다른 범위에서 종료한 실행을 근거로 씀: {', '.join(foreign)}. 그 저널과 보고서도 함께 보존한다.")
    if unknown_scopes:
        warnings.append(f"색인을 확인할 수 없는 다른 범위가 있음: {', '.join(unknown_scopes)}. 그 범위가 이 실행을 근거로 "
                        '쓰는지 알 수 없어 압축 가능 여부를 확정하지 않는다.')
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
        as_of=as_of, scope=scope, **_named(known_runs),
        selection=_selection(mode, limit, known_runs, len(archives.keys() | set(lost)), len(window), omitted, recovery,
                             undated),
        runs=runs, totals=totals, monthly=monthly, growth=_growth(runs), index=index, unidentified=unidentified,
        samples=samples(headers, unclosed),
        weekly=weekly(headers, window, known_runs, credits, as_of, mode=mode, omitted=omitted, unpriced=unpriced,
                      stored=stored),
        indicators=indicators(window, known_runs, credits, omitted=omitted, unpriced=unpriced,
                              abandoned={row['id']: row['purpose'] for row in unclosed
                                         if row['status'] == 'abandoned' and row['id'] not in skipped}),
        warnings=warnings, reads=reads.result())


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
