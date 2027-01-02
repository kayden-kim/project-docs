"""Derive what maintenance achieved from sealed records, as a whole and per week. Pure functions: nothing opens a file.

Only a run that declared the purpose `operation` proves a real deployment, reduction, incident or saving. An exercise,
or a run that declared nothing, still took time: that time is part of every investment, and its outcomes stay apart.
None means that something was never recorded or measured; 0 means measured as zero. Nothing is extrapolated.
"""

from datetime import datetime, timedelta, timezone
from statistics import median

from ledger import purpose
from portfolio import estimate_savings


DECISIONS = ('deployed', 'unconfirmed', 'rejected', 'deferred')
# A run that did not declare its purpose is never assumed to be regular maintenance.
PURPOSES = ('operation', 'exercise', 'unknown')
GOALS = {'repair': 'repair', 'coverage': 'coverage', 'speed': 'optimization', 'simplify': 'optimization'}
OUTCOMES = {'detected': 'detected', 'missed': 'missed', 'reduction_regression': 'regressions'}
# Why a measured saving is credited to no change. A change ID alone may name a change of any run.
UNATTRIBUTED = {
    'unknown_purpose': '목적을 기록하지 않은 실행이 낸 실측',
    'undated': '비교 기간을 적지 않은 실측',
    'missing_changes': '귀속할 변경을 적지 않은 실측',
    'short_changes': '실행 ID 없이 변경 ID만 적어 귀속할 수 없는 실측',
    'not_deployed': '귀속한 변경의 실제 운영 최종 반영을 확인할 수 없거나 그 전의 기간이 섞인 실측',
    'early_claim': '최종 확인보다 앞선 반영 시각을 적은 실측',
}
WEEK = timedelta(days=7)
LONG_TERM = 4


def cohorts(records):
    """Split the records by purpose, in order. One purpose never settles the open work of another."""
    found = {kind: [] for kind in PURPOSES}
    for record in records:
        found[purpose(record)].append(record)
    return found


def closed(record):
    return datetime.fromisoformat(record['started']) + timedelta(milliseconds=record['elapsed_ms'])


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


def _reported(history):
    """Return the incidents of each purpose by ID, and its deployed reductions as {run: number of removed checks}."""
    incidents, reduced = ({kind: {} for kind in PURPOSES} for _ in range(2))
    for record in history:
        if 'operations' not in record:
            continue
        facts, kind = record['operations'], purpose(record)
        for row in facts['incidents']:
            # Reporting an incident again may correct it, but never moves it to a later run.
            first = incidents[kind].get(row['id']) or dict(
                run=record['id'], earlier_reductions=list(reduced[kind]),
                unclassified_reductions=[] if kind == 'unknown' else list(reduced['unknown']))
            incidents[kind][row['id']] = row | {
                key: first[key] for key in ('run', 'earlier_reductions', 'unclassified_reductions')}
        removed = sum(len(row['reductions']) for row in facts['changes'] if row['decision'] == 'keep')
        if record['complete'] and removed:
            reduced[kind][record['id']] = removed
    return incidents, reduced


def _outcomes(history, known, incidents, reduced, abandoned, compacted):
    """Describe the runs of one purpose. `known` adds older runs, whose defects may still be open."""
    operations = [(record, record['operations']) for record in history if 'operations' in record]

    def reported(outcome):
        # Silence is not evidence that nothing was detected or missed.
        return [row for row in incidents.values() if row['outcome'] == outcome] or None

    def count(test):
        return sum(1 for record, facts in operations if test(record, facts)) if operations else None

    timed = operations and all(facts['remaining_ms'] is not None for _, facts in operations)
    attempts = [item['candidate'] for _, facts in operations for item in facts['changes']]
    repeats = len(attempts) - len(set(attempts))
    resumed = [record for record, facts in operations if facts['resumes']]
    recovered = sum(record['complete'] for record in resumed)
    defects = {row['id']: row['status'] for record in known for row in record['defects']}
    detected, missed, regressions = map(reported, OUTCOMES)
    return dict(
        sealed=len(history), decisions=_decisions(operations) if operations else None,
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
        overdue=count(lambda _, facts: facts['remaining_ms'] < 0) if timed else None,
        defects=dict(registered=len(defects), unresolved=sorted(key for key, status in defects.items() if status != 'fixed'),
                     detected=detected, missed=missed,
                     # Without a report of each kind, the other kind may simply have gone unreported.
                     detection_rate=len(detected) / (len(detected) + len(missed)) if detected and missed else None),
        reductions=dict(runs=list(reduced) if operations else None, tests=sum(reduced.values()) if operations else None,
                        regressions=regressions))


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
    return found, conflicts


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


def _stated(realized):
    """Keep change IDs without a run ID apart, so that restating the same evidence with both can complete it."""
    row = {key: value for key, value in realized.items() if key != 'changes'}
    if names := realized.get('changes'):
        full = all(name.count('/') == 1 and all(name.split('/')) for name in names)
        row['changes' if full else 'short'] = sorted(names)
    return row


def attribute(history):
    """Credit each measured saving to the changes that it names as `run ID/change ID`, or say why that is unknown.

    A name counts only when that operational run completed with the change before the measured period began.
    """
    adopted, rows = {}, {kind: [] for kind in PURPOSES}
    for record in history:
        facts, kind = record.get('operations') or {}, purpose(record)
        if kind == 'operation' and record['complete']:
            adopted.update((f"{record['id']}/{row['id']}", dict(run=record['id'], moment=closed(record), goal=row.get('goal')))
                           for row in facts['changes'] if row['decision'] == 'keep')
        if facts.get('realized'):
            rows[kind].append(_stated(facts['realized']))
    proofs = _distinct(rows['operation'])[0]
    # A run without a purpose proves no saving, but its different value for the same source still casts doubt.
    claims, conflicts = _distinct([*rows['operation'], *rows['unknown']])
    conflicts |= {source for source, row in claims.items() if 'short' in row and 'changes' in row
                  and {name.rpartition('/')[2] for name in row['short']} != {name.partition('/')[2] for name in row['changes']}}

    def doubt(source, row):
        if source not in proofs:
            return 'unknown_purpose'
        if 'start' not in row:
            return 'undated'
        if 'changes' not in row:
            return 'short_changes' if 'short' in row else 'missing_changes'
        moments = [adopted[name]['moment'] for name in row['changes'] if name in adopted]
        if len(moments) < len(row['changes']) or max(moments) > datetime.fromisoformat(row['start']):
            return 'not_deployed'
        if 'deployed' in row and datetime.fromisoformat(row['deployed']) < max(moments):
            return 'early_claim'

    credited, unattributed = {}, []
    for source in claims:
        row = proofs.get(source, claims[source])
        if reason := doubt(source, row):
            short = row.get('short', ())
            unattributed.append(dict(
                evidence=source, saved_ms=row['saved_ms'], start=row.get('start'), end=row.get('end'), reason=reason,
                changes=row.get('changes', list(short)),
                # Possible meanings to restate the evidence with. Even a single one is not proof.
                candidates=[name for name in adopted if name.partition('/')[2] in short]))
        else:
            credited[source] = row
    return dict(adopted=adopted, proofs=proofs, credited=credited, unattributed=unattributed,
                conflicts=sorted(conflicts), overlaps=_periods(credited)[1])


def _spending(history):
    """Divide the elapsed time of these runs by goal. What no single change caused stays shared, never spread."""
    goals = {goal: dict(changes=0, wall_ms=0, command_ms=0, rejected_wall_ms=0) for goal in dict.fromkeys(GOALS.values())}
    shared = dict(wall_ms=0, command_ms=0)
    unclassified = dict(runs=[], elapsed_ms=0, command_ms=0)
    for record in history:
        changes = record.get('operations', {}).get('changes')
        if changes is None or any(row.get('goal') not in GOALS or row.get('wall_ms') is None for row in changes):
            unclassified['runs'].append(record['id'])
            unclassified['elapsed_ms'] += record['elapsed_ms']
            unclassified['command_ms'] += record['command_ms']
            continue
        for row in changes:
            goal = goals[GOALS[row['goal']]]
            goal['changes'] += 1
            goal['wall_ms'] += row['wall_ms']
            goal['command_ms'] += row['command_ms']
            goal['rejected_wall_ms'] += row['wall_ms'] if row['decision'] in ('revert', 'defer') else 0
        # Every time is rounded to a millisecond, so the parts may exceed the whole by a few.
        shared['wall_ms'] += max(0, record['elapsed_ms'] - sum(row['wall_ms'] for row in changes))
        shared['command_ms'] += record['command_ms'] - sum(row['command_ms'] for row in changes)
    return dict(goals, shared=shared, unclassified=unclassified)


def _gap(reason, items=()):
    return dict(reason=reason, items=list(items))


def _uncovered(spans, proofs, moments):
    """Yield why the periods do not run on from the first of these deployments. A period is never split pro rata."""
    if not moments:
        yield _gap('측정 종료 전에 실제 운영에서 최종 반영한 변경이 없음')
        return
    reached = min(moments)
    # Nothing can be saved between the confirmation and a documented later deployment.
    if 'deployed' in (first := proofs[spans[0][2]]):
        reached = max(reached, datetime.fromisoformat(first['deployed']))
    for start, stop, _ in spans:
        if start > reached:
            yield _gap('반영 뒤 절감을 재지 않은 구간', [f'{reached.isoformat()} ~ {start.isoformat()}'])
        reached = max(reached, stop)


def _net_savings(history, found, omitted, unpriced, until=None):
    """Set the savings measured up to one moment against the elapsed time of every run before that moment.

    `net_ms` pays for the whole maintenance. `optimization` pays only for the speed and simplify changes, adopted or not,
    and shows the shared time that it leaves out. Every purpose adds to the cost, but only an operation deploys.
    `unpriced` maps runs without a trusted closing summary to their start, or to None. Every gap leaves a balance
    unknown, because the missing part could turn its sign. `until` leaves out the periods that begin later.
    """
    own = dict(cost_ms=None, shared_ms=None, net_ms=None, gaps=[])
    result = dict(start=None, end=None, deployed=None, saved_ms=None, elapsed_ms=None, net_ms=None, runs=[], later=[],
                  exercises=[], unclassified=[], gaps=[], optimization=own)

    def gap(reason, items=()):
        for balance in (result, own):
            balance['gaps'].append(_gap(reason, items))

    def relevant(row):
        return not (until and row.get('start')) or datetime.fromisoformat(row['start']) < until

    proofs = {source: row for source, row in found['proofs'].items() if relevant(row)}
    if not proofs:
        gap('실제 운영에서 실측한 절감 기록이 없음')
    for reason, label in UNATTRIBUTED.items():
        if items := [row['evidence'] for row in found['unattributed'] if row['reason'] == reason and relevant(row)]:
            gap(label, items)
    if not proofs or any('start' not in row for row in proofs.values()):
        return result
    spans, overlaps = _periods(proofs)
    end = max(stop for _, stop, _ in spans)
    included = [record for record in history if datetime.fromisoformat(record['started']) < end]
    names = {record['id'] for record in included}
    result.update(start=spans[0][0].isoformat(), end=end.isoformat(), runs=[record['id'] for record in included],
                  later=[record['id'] for record in history[len(included):]],
                  exercises=[record['id'] for record in included if purpose(record) == 'exercise'],
                  unclassified=[record['id'] for record in included if purpose(record) == 'unknown'])
    if found['conflicts']:
        gap('같은 근거에 서로 다른 값이나 기간', found['conflicts'])
    if overlaps:
        gap('기간이 겹치는 실측', overlaps)
    if omitted:
        gap('이번 집계에서 뺀 실행의 비용과 절감', omitted)
    if unknown := [name for name, started in unpriced.items() if not started or datetime.fromisoformat(started) < end]:
        gap('경과를 알 수 없는 실행', unknown)
    if unrecorded := [record['id'] for record in included if 'operations' not in record]:
        gap('운영 기록이 없는 실행', unrecorded)
    if crossing := [record['id'] for record in included if closed(record) > end]:
        gap('측정 종료 시각에 걸친 실행', crossing)
    # Elapsed times are rounded to a millisecond, so adjacent runs may appear to touch.
    if shared := [after['id'] for before, after in zip(included, included[1:])
                  if closed(before) - datetime.fromisoformat(after['started']) > timedelta(milliseconds=1)]:
        gap('앞 실행과 경과 시간이 겹치는 실행', shared)
    kept = {name: row for name, row in found['adopted'].items() if row['run'] in names}
    tuned = {name: row for name, row in kept.items() if GOALS.get(row['goal']) == 'optimization'}
    if kept:
        result['deployed'] = min(row['moment'] for row in kept.values()).isoformat()
    result['gaps'] += _uncovered(spans, proofs, [row['moment'] for row in kept.values()])
    own['gaps'] += _uncovered(spans, proofs, [row['moment'] for row in tuned.values()])
    spending = _spending(included)
    if spending['unclassified']['runs']:
        own['gaps'].append(_gap('목적별 경과가 없는 실행', spending['unclassified']['runs']))
    else:
        own.update(cost_ms=spending['optimization']['wall_ms'], shared_ms=spending['shared']['wall_ms'])
    # A repair or an added check also changes how long the suite takes.
    if mixed := [source for source in proofs if set(found['credited'].get(source, {}).get('changes', ())) - tuned.keys()]:
        own['gaps'].append(_gap('수정·보강의 영향과 나누지 않은 실측', mixed))

    saved = sum(row['saved_ms'] for row in proofs.values())
    if not result['gaps']:
        elapsed = sum(row['elapsed_ms'] for row in included)
        result.update(saved_ms=saved, elapsed_ms=elapsed, net_ms=saved - elapsed)
    if not own['gaps']:
        own['net_ms'] = saved - own['cost_ms']
    return result


def _agent_costs(history, unpriced):
    """Sum per currency, never across. A run without a record leaves each sum a lower bound."""
    rows = [dict(run=record['id'], **cost) for record in history
            if (cost := record.get('operations', {}).get('agent_cost'))]
    proofs, conflicts = _distinct({key: value for key, value in row.items() if key != 'run'} for row in rows)
    priced = {row['run'] for row in rows}
    missing = [*(record['id'] for record in history if record['id'] not in priced), *unpriced]
    return dict(runs=rows, recorded_micros=_amounts(proofs.values()) if rows and not conflicts else None,
                conflicts=sorted(conflicts), missing=missing, complete=bool(rows) and not missing and not conflicts)


def _amounts(costs):
    totals = {}
    for row in costs:
        totals[row['currency']] = totals.get(row['currency'], 0) + row['amount_micros']
    return totals


def indicators(history, known, found, *, omitted=(), unpriced=None, abandoned=None, compacted=False):
    """Describe the runs in `history`. Defects follow every run in `known`, since an old one may still be open.

    The outcomes at the top are those of real operation. `other_purposes` holds the same for the rest, or None without
    such runs. Costs cover every purpose. `found` is the result of attribute for the same history.
    `abandoned` maps such runs to their purpose, or is None when nobody looked for them.
    `compacted` says that the index dropped candidate rows.
    """
    unpriced = unpriced or {}
    incidents, reduced = _reported(history)
    records, all_known = cohorts(history), cohorts(known)
    outcomes = {kind: _outcomes(
        records[kind], all_known[kind], incidents[kind], reduced[kind],
        None if abandoned is None else [name for name, declared in abandoned.items() if declared == kind], compacted)
        for kind in PURPOSES}
    others = {kind: outcomes[kind] if records[kind] or all_known[kind] else None for kind in PURPOSES[1:]}
    savings = []
    for record in history:
        estimated = [{key: row[key] for key in ('id', 'saved_ms', 'daily_saved_ms', 'payback_days', 'reason')}
                     for row in estimate_savings(record)]
        realized = record.get('operations', {}).get('realized')
        if estimated or realized:
            savings.append(dict(run=record['id'], purpose=purpose(record), estimated=estimated, realized=realized))
    credited = found['credited']
    return dict(
        outcomes['operation'], sealed=len(history), other_purposes=others,
        unrecorded=[record['id'] for record in history if 'operations' not in record],
        realized_ms=(sum(row['saved_ms'] for row in credited.values())
                     if credited and not found['conflicts'] and not found['overlaps'] else None),
        realized_conflicts=found['conflicts'], realized_overlaps=found['overlaps'], unattributed=found['unattributed'],
        net=_net_savings(history, found, omitted, unpriced), agent_cost=_agent_costs(history, unpriced),
        cost=dict(elapsed_ms=sum(record['elapsed_ms'] for record in history),
                  command_ms=sum(record['command_ms'] for record in history),
                  rejected_ms=sum(record['cost']['commands'].get(bucket, 0) for record in history
                                  for bucket in ('revert', 'defer'))
                  if all('commands' in record.get('cost', {}) for record in history) else None,
                  by_goal=_spending(history)) if history else None,
        savings=savings)


def samples(headers, unclosed):
    """Follow the scope over time, one group per declared purpose. This counts what happened and derives no effect.

    `headers` covers every closed run. `unclosed` lists the runs that never closed, or is None when nobody looked.
    No schedule is known here, so a gap is only time in which no run was recorded.
    """
    result = {}
    for kind in PURPOSES:
        rows = [dict(row, id=name) for name, row in headers.items() if (row['purpose'] or 'unknown') == kind]
        open_runs = None if unclosed is None else [row for row in unclosed if row['purpose'] == kind]
        attempts = sorted((row for row in [*rows, *(open_runs or ())] if row['started']),
                          key=lambda row: (row['started'], row['id']))
        starts = [datetime.fromisoformat(row['started']) for row in attempts]
        gaps = [dict(after=before['id'], before=after['id'], days=round(max(
                    timedelta(0), start - begun - timedelta(milliseconds=before.get('elapsed_ms') or 0)) / timedelta(days=1), 3))
                for before, after, begun, start in zip(attempts, attempts[1:], starts, starts[1:])]
        finished = [row.get('complete') is True for row in attempts if row.get('status') != 'active']

        def total(key):
            values = [row[key] for row in rows if row[key] is not None]
            if not values or not isinstance(values[0], dict):
                return sum(values) if values else None
            return {name: sum(value.get(name, 0) for value in values) for name in sorted(set().union(*values))}

        sums = {key: total(key) for key in ('elapsed_ms', 'command_ms', 'decisions', 'incidents', 'commands',
                                            'interruptions', 'resumes')}
        result[kind] = dict(
            sums, closed=len(rows), complete=sum(row['complete'] is True for row in rows),
            incomplete=sum(row['complete'] is False for row in rows),
            unclosed=None if open_runs is None else [dict(id=row['id'], status=row['status']) for row in open_runs],
            first=starts[0].isoformat() if starts else None, last=starts[-1].isoformat() if starts else None,
            days=len({start.astimezone(timezone.utc).date() for start in starts}),
            longest_gap=max(gaps, key=lambda row: row['days'], default=None),
            # Attempts since the latest complete one; the series shows whether recent nights still finish.
            unfinished_streak=finished[::-1].index(True) if True in finished else len(finished),
            # A sum covers only the runs that recorded it. This tells how many did not.
            unrecorded={key: missing for key in sums if (missing := sum(row[key] is None for row in rows))})
    return result


def _monday(moment):
    day = moment.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return day - timedelta(days=day.weekday())


def _total(values):
    """One unknown part leaves the sum unknown."""
    values = list(values)
    return None if None in values else sum(values)


def _reported_total(values):
    """Sum what was reported. Only silence everywhere is unknown, since silence is never a measured zero."""
    values = [value for value in values if value is not None]
    return sum(values) if values else None


def _defect_events(known):
    """Map each operational run to the defects that it registered first, and to those that it confirmed as fixed."""
    registered, fixed, status = {}, {}, {}
    for record in known:
        for row in record['defects']:
            if row['id'] not in status:
                registered.setdefault(record['id'], []).append(row['id'])
            if row['status'] == 'fixed' != status.get(row['id']):
                fixed.setdefault(record['id'], []).append(row['id'])
            status[row['id']] = row['status']
    return registered, fixed


def _repeats(history):
    """Map each run to the number of its attempts at a candidate that an earlier attempt already covered."""
    seen, result = set(), {}
    for record in history:
        tried = [row['candidate'] for row in record['operations']['changes']]
        result[record['id']] = len(tried) - len(set(tried) - seen)
        seen.update(tried)
    return result


def _suite_times(records):
    """Group the final whole-suite times measured by the maintenance itself. Only equal work on one machine compares."""
    groups = {}
    for record in records:
        if sample := record.get('final_sample'):
            groups.setdefault((record['environment'], sample['workload']), []).append(sample['elapsed_ms'])
    return [dict(environment=environment, workload=workload, samples_ms=times, median_ms=round(median(times)))
            for (environment, workload), times in groups.items()]


def _window(weeks):
    """Sum full weeks. Savings stay out, because a measured period need not match them; `net_ms` is the latest balance."""
    measured = [row for week in weeks for row in week['savings']]
    return dict(
        start=weeks[0]['start'], end=weeks[-1]['end'], observed=sum(map(_observed, weeks)),
        runs={key: sum(week['runs'][key] for week in weeks) for key in weeks[0]['runs']},
        maintenance_ms=_total(week['maintenance_ms']['total'] for week in weeks),
        decisions={key: _total(week['decisions'][key] for week in weeks) for key in DECISIONS},
        **{key: _total(week[key] for week in weeks) for key in (
            'interrupted', 'resumed', 'recovered', 'repeated', 'reduced_tests', 'added_bytes')},
        **{key: _reported_total(None if week[key] is None else len(week[key]) for week in weeks)
           for key in OUTCOMES.values()},
        defects={key: sum(len(week['defects'][key]) for week in weeks) for key in ('registered', 'fixed')},
        net_ms=measured[-1]['net_ms'] if measured else None,
        unpriced=[name for week in weeks for name in week['unpriced']],
        unread=[name for week in weeks for name in week['unread']])


def _observed(week):
    return bool(week['runs']['complete'] + week['runs']['incomplete'])


def weekly(headers, history, known, found, as_of, *, mode, omitted=(), unpriced=None, stored=None, compacted=False):
    """Follow real operation per UTC week from the first recorded run to `as_of`. A run belongs to the week it began in.

    Counts and maintenance time come from the header of every closed run. What needs the closing summary is None in a
    week whose summaries were not all read (`unread`). Times with `unpriced` runs are lower bounds.
    Three times are never mixed: `maintenance_ms` is what maintenance took, `suites` what its final check of the whole
    suite took, and `savings` what was measured outside, such as in the CI. A measured period is never split: it is
    listed in the week of its last half week, with its own dates and the balance of everything up to its end.
    `stored` lists (start, bytes) of the runs whose files were measured, with None for bytes that are unknown.
    `recent` and `previous` cover four full weeks each, or are None while there are fewer.
    """
    unpriced = unpriced or {}
    started = {name: datetime.fromisoformat(row['started']) for name, row in headers.items() if row['started']}
    lost = {name: datetime.fromisoformat(moment) for name, moment in unpriced.items() if moment}
    bodies = {record['id']: record for record in history}
    operations = cohorts(history)['operation']
    incidents, reduced = (rows['operation'] for rows in _reported(history))
    registered, fixed = _defect_events(cohorts(known)['operation'])
    repeats = None if omitted else _repeats(operations)
    bills = _agent_costs(history, ())
    first_bills = {row['evidence']: row for row in reversed(bills['runs'])}
    billed_runs = {row['run'] for row in bills['runs']}
    savings = {}
    for start, end, source in _periods(found['credited'])[0]:
        row = found['credited'][source]
        net = _net_savings(history, found, omitted, unpriced, until=end)
        savings.setdefault(_monday(max(start, end - WEEK / 2)), []).append(dict(
            evidence=source, start=row['start'], end=row['end'], days=round((end - start) / timedelta(days=1), 3),
            changes=row['changes'], saved_ms=row['saved_ms'], net_ms=net['net_ms'],
            optimization_net_ms=net['optimization']['net_ms'], gaps=net['gaps']))

    moments = [*started.values(), *lost.values()]
    now = datetime.fromisoformat(as_of)
    begin = at = _monday(min(moments)) if moments else None
    last = _monday(max([now, *moments]))
    weeks = []
    while at and at <= last:
        end = at + WEEK
        names = [name for name, moment in started.items() if at <= moment < end]
        groups = {kind: [name for name in names if (headers[name]['purpose'] or 'unknown') == kind] for kind in PURPOSES}
        real = [headers[name] for name in groups['operation']]
        records = [bodies[name] for name in groups['operation'] if name in bodies]
        unread = [name for name in names if name not in bodies]
        whole = len(records) == len(real)
        absent = [name for name, moment in lost.items() if at <= moment < end]
        spent = {kind: _total(headers[name]['elapsed_ms'] for name in groups[kind]) for kind in PURPOSES}
        decisions = [(row['complete'], row['decisions'] or {}) for row in real]

        def decided(decision, *complete):
            return sum(counts.get(decision, 0) for done, counts in decisions if done in complete)

        reported = {key: [row['id'] for row in incidents.values() if row['run'] in groups['operation']
                          and row['outcome'] == outcome] or None if whole else None for outcome, key in OUTCOMES.items()}
        billed = [row for row in first_bills.values() if row['run'] in names]
        sizes = None if stored is None else [size for moment, size in stored if at <= datetime.fromisoformat(moment) < end]
        weeks.append(dict(
            start=at.isoformat(), end=end.isoformat(), partial='current' if end > now else 'first' if at == begin else None,
            runs=dict(complete=sum(row['complete'] is True for row in real),
                      incomplete=sum(row['complete'] is not True for row in real),
                      exercise=len(groups['exercise']), unknown=len(groups['unknown'])),
            maintenance_ms=dict(spent, total=_total(spent.values())),
            command_ms=_total(headers[name]['command_ms'] for name in names),
            decisions=dict(deployed=decided('keep', True), unconfirmed=decided('keep', False),
                           rejected=decided('revert', True, False), deferred=decided('defer', True, False)),
            interrupted=sum(bool(row['interruptions']) for row in real), resumed=sum(bool(row['resumes']) for row in real),
            recovered=sum(bool(row['resumes']) and row['complete'] is True for row in real),
            repeated=None if repeats is None else sum(repeats[record['id']] for record in records),
            on_hold=None if compacted or not whole else sorted({
                row['id'] for record in records for row in record['candidates'] if row['status'] == 'defer'}),
            **reported, defects={key: [item for name in groups['operation'] for item in events.get(name, ())]
                                 for key, events in (('registered', registered), ('fixed', fixed))},
            reduced_tests=sum(reduced.get(name, 0) for name in groups['operation']) if whole else None,
            suites=_suite_times(records) if whole else None,
            agent_micros=_amounts(billed) if billed and not bills['conflicts'] else None,
            agent_missing=[name for name in names if name not in billed_runs] + absent,
            savings=savings.get(at, []),
            added_bytes=None if sizes is None else _total(sizes),
            unpriced=absent, unread=unread))
        at = end

    full = [week for week in weeks if not week['partial']]
    observed = sum(map(_observed, full))
    latest = next((record for record in reversed(operations) if record.get('final_sample')), None)
    limits = []

    def limit(code, reason, items=()):
        limits.append(dict(code=code, reason=reason, items=list(items)))

    if mode != 'full':
        limit('partial_view', '일부 자료만 읽어 원본 손상과 읽지 않은 실행의 내용은 미확인')
    if missing := sorted({*omitted, *(name for name in headers if name not in bodies)}):
        limit('unread_runs', '종료 요약을 읽지 않은 실행: 사건·축소·반복·절감은 미확인', missing)
    if unpriced:
        limit('unpriced_runs', '경과를 모르는 실행: 유지보수 경과는 하한이며 그 뒤의 순절감은 미확인', sorted(unpriced))
    if undated := sorted(name for name, row in headers.items() if not row['started']):
        limit('undated_runs', '시작 시각을 몰라 어느 주에도 넣지 못한 실행', undated)
    if unclassified := sorted(name for name, row in headers.items() if not row['purpose']):
        limit('unknown_purpose', '목적을 기록하지 않은 실행: 투자 시간에만 포함하고 성과로 세지 않음', unclassified)
    if observed < LONG_TERM:
        limit('short_term', f'실제 운영 기록이 있는 온전한 주가 {observed}주뿐이라 장기 추세를 판단하지 않음')
    if not incidents:
        limit('no_incidents', '검출·미검출·축소 뒤 회귀를 보고한 근거가 없음: 결함 없음으로 보지 않음')
    if not found['credited']:
        limit('no_savings', '변경에 귀속할 수 있는 실측 절감이 없음')
    if found['unattributed']:
        limit('unattributed_savings', '귀속을 확인할 수 없어 뺀 실측 절감', [row['evidence'] for row in found['unattributed']])
    if found['conflicts'] or found['overlaps']:
        limit('disputed_savings', '값이 충돌하거나 기간이 겹쳐 순절감을 계산하지 않는 실측',
              [*found['conflicts'], *found['overlaps']])
    limit('ci_latency', '프로젝트 CI의 절대 대기 시간은 기록하지 않음. savings는 외부에서 잰 증감, suites는 유지보수가 '
          '직접 실행한 최종 전체 검사 시간, maintenance_ms는 유지보수에 쓴 시간')
    return dict(
        mode=mode, as_of=as_of, observed_weeks=observed, long_term=observed >= LONG_TERM, weeks=weeks,
        recent=_window(full[-LONG_TERM:]) if len(full) >= LONG_TERM else None,
        previous=_window(full[-2 * LONG_TERM:-LONG_TERM]) if len(full) >= 2 * LONG_TERM else None,
        suite=latest and dict(environment=latest['environment'], workload=latest['final_sample']['workload']),
        limits=limits)
