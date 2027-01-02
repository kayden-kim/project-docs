"""Keep observed work and adopted conditions across experiments and runs, without treating a past pass as a fresh one."""

from comparison import baseline_issues, check_outcomes, facts, layer, short, summarize, text
from evidence import digest
from portfolio import group_observations, judge


def scoped(plan, names, added=()):
    """select_suites already rejected splitting an observation or a caller dependency."""
    if len(names) == len(plan['suites']):
        return plan
    included = set(names)

    def selected(test):
        return test.partition('::')[0] in included

    return dict(plan, suites={k: plan['suites'][k] for k in names},
                coverage={k: row for k, row in plan['coverage'].items()
                          if k in added or any(selected(t) for t in row['tests']) or not row['tests'] and any(
                              plan['suites'][name]['layer'] == row['layer'] for name in names)},
                protected=[t for t in plan.get('protected', ()) if selected(t)],
                minimums={t: limit for t, limit in plan.get('minimums', {}).items() if selected(t)},
                exceptions={t: rule for t, rule in plan.get('exceptions', {}).items() if selected(t)})


def last_observed(state):
    """Keep the first clean original baseline, not a rejected copy's results. Only a kept trial replaces it."""
    expected = {}
    for run in state.get('baselines', ()):
        if not run.get('error') and not run['interruption'] and not run['reused']:
            expected[run['suite']] = run
    for change in state['changes']:
        if change['decision'] == 'keep':
            for run in change['runs'][-1]:
                expected[run['suite']] = run
        elif change['decision'] in ('defer', 'revert') and change['base'] == state['initial']:
            for batch in change['runs']:
                if not batch or batch[0]['warmup'] or batch[0]['side'] != 'before':
                    continue
                for run in batch:
                    if run['tree'] == state['initial'] and not check_outcomes(state['plan'], run):
                        expected.setdefault(run['suite'], run)
                break
    return expected


def check_continuity(expected, runs):
    for run in runs:
        name = run['suite']
        if name in expected and (issues := baseline_issues(expected[name], run)):
            raise ValueError(f'{name}: 직전 검증과 검사 집합·판정·작업량 불일치: ' + '; '.join(issues))


def records(state):
    # A probe can precede or follow any experiment. Wall clocks can move during the night.
    rows = [r for change in state['changes'] for batch in change['runs'] for r in batch]
    rows.extend(state['probes'])
    rows.extend(state.get('baselines', ()))
    rows.extend(run for change in state['changes'] for run in change.get('red_runs', ()))
    rows.extend(item['run'] for change in state['changes'] for item in change.get('replays', ()))
    rows.extend(item['run'] for attempt in state['finals'] for item in attempt.get('replays', ()))
    rows.extend(r for attempt in state['finals'] for r in attempt['runs'])
    for owner in (*state['changes'], *state['finals']):
        for proof in owner.get('rechecks', ()):
            rows.extend(proof['runs'])
            rows.extend(item['run'] for item in proof['replays'])
    rows.sort(key=lambda r: r['sequence'])
    return rows


def observations(runs):
    return [dict(test=r['suite'] + '::' + key, mode=r.get('mode', 'suite'), status=status, tree=r['tree'])
            for r in runs if not r.get('replay') for key, status in r['cases'].items()]


def check_stability(runs, target):
    # Judge only observations of this exact input, using the same ordering and rules as the report.
    grouped = group_observations({'observations': observations(r for r in runs if r['tree'] == target)})
    unstable = [test for test, rows in grouped.items() if judge(rows) in ('flaky', 'error')]
    if unstable:
        raise ValueError('첫 실행 누락·실행 오류 또는 불안정 시험: ' + ', '.join(unstable))


def observation_key(plan, row):
    tests = sorted(row['tests'])
    suites = {test.partition('::')[0] for test in tests}
    return digest([dict(row, tests=tests), {name: plan['suites'][name] for name in suites},
                   sorted(set(tests) & set(plan.get('protected', ()))),
                   {t: plan.get('minimums', {}).get(t) for t in tests}])


def condition_map(plan):
    """What each adopted condition promises, in the form that a later run compares with its own plan.

    A protected test that no condition links gets its own `protected:<test ID>` entry without a scenario.
    """
    protected, minimums = set(plan.get('protected', ())), plan.get('minimums', {})

    def entry(tests, regressions=(), **fields):
        return dict(fields, tests=sorted(tests), protected=sorted(protected & set(tests)),
                    regressions=sorted(regressions), minimums={t: minimums[t] for t in sorted(tests) if t in minimums})

    conditions = {key: entry(row['tests'], row.get('regressions', ()), scenario=row['scenario'], layer=row['layer'],
                             expectation=digest(row['observe'])) for key, row in plan['coverage'].items()}
    linked = {test for row in plan['coverage'].values() for test in row['tests']}
    for test in sorted((protected | minimums.keys()) - linked):
        key = 'protected:' + test
        if key in conditions:
            raise ValueError(f'{key}: 독립 보호 검사와 관찰 조건의 ID가 겹칩니다.')
        conditions[key] = entry([test], scenario=None, layer=layer(plan, test), expectation=None)
    return conditions


def validate_approvals(approvals):
    if not isinstance(approvals, dict):
        raise ValueError('condition_approvals: 조건 ID별 승인 근거가 필요합니다.')
    for key, reference in approvals.items():
        text(key)
        text(reference)


def _guards(condition):
    return {*condition['protected'], *condition['regressions']}


def compare_conditions(previous, current, approvals):
    """List how `current` differs from the conditions of the previous complete run. None means they were not recorded.

    Protection, regressions and adopted minimums require their own approval: a test
    shared with another condition proves nothing about this one. Pass the plan fixed at the start as `current`.
    Reductions made during the run have their own gate, which no approval reaches.
    """
    validate_approvals(approvals)
    if previous is None:
        return []
    linked = {test: row for row in current.values() for test in row['tests']}
    changes = []

    def report(key, kind, loss, **detail):
        row = dict(id=key, kind=kind, blocked=loss and key not in approvals, **detail)
        if loss and key in approvals:
            row['approval'] = approvals[key]
        changes.append(row)

    for key, before in sorted(previous.items()):
        guarded = _guards(before)
        mandatory = bool(guarded or before['minimums'])
        after = current.get(key)
        if before['scenario'] is None:
            # Linking a standalone test is fine, but its protection, layer and floors must still hold.
            test, = before['tests']
            if test in linked:
                row = linked[test]
                after = dict(row, scenario=None, expectation=None, tests=[test])
        if after is None:
            report(key, 'dropped', mandatory, tests=before['tests'])
            continue
        if fields := {name: [before[name], after[name]] for name in ('scenario', 'expectation')
                      if before[name] != after[name]}:
            report(key, 'changed', mandatory, fields=fields)
        if before['layer'] != after['layer']:
            report(key, 'moved', mandatory, before=before['layer'], after=after['layer'])
        old, new = set(before['tests']), set(after['tests'])
        removed, unprotected = old - new, guarded & new - _guards(after)
        if old != new or unprotected:
            report(key, 'linked', bool(mandatory and (removed or unprotected)), added=sorted(new - old),
                   removed=sorted(removed), unprotected=sorted(unprotected))
        lowered = []
        for test in sorted(before['minimums'].keys() & new):
            limits = facts(after['minimums'].get(test, {}))
            lowered += [f"{test}: {'.'.join(path)} {floor} → {limits.get(path, '없음')}"
                        for path, floor in facts(before['minimums'][test]).items() if short(path, limits.get(path), floor)]
        if lowered:
            report(key, 'weakened', True, minimums=lowered)
    for key in sorted(current.keys() - previous.keys()):
        if current[key]['scenario'] is not None:
            report(key, 'added', False, tests=current[key]['tests'])
    return changes


def condition_lines(changes):
    lines = []
    for row in changes:
        kind = row['kind']
        if kind == 'dropped':
            detail = '조건 삭제 · 이전 검사 ' + (', '.join(row['tests']) or '없음')
        elif kind == 'added':
            detail = '조건 추가 · 검사 ' + (', '.join(row['tests']) or '없음')
        elif kind == 'changed':
            detail = ' · '.join('기대 관찰값 변경' if name == 'expectation' else f'시나리오 {old} → {new}'
                                for name, (old, new) in row['fields'].items())
        elif kind == 'moved':
            detail = f"검증 계층 {row['before']} → {row['after']}"
        elif kind == 'linked':
            detail = ' · '.join(f"{label} {', '.join(row[name])}" for name, label in (
                ('added', '검사 연결 추가'), ('removed', '검사 연결 해제'), ('unprotected', '보호 해제')) if row[name])
        else:
            detail = '최소 작업량 하향 · ' + ', '.join(row['minimums'])
        status = '**승인 필요**' if row['blocked'] else f"승인({row['approval']})" if 'approval' in row else '변경'
        lines.append(f"- {status} · {row['id']} · {detail}")
    return lines


def coverage_status(state, plan, runs, target, previous):
    """An attestation binds the review, not the outcome. Every current witness still has to pass.

    A review from an earlier run holds only while the input stays the one it read. A change to any file ends it, even
    one whose declared impact leaves out these tests; a review in this run replaces it.
    """
    complete = state['complete']
    if complete:
        final = [r for r in state['finals'][-1]['runs'] if r['side'] == 'final']
        seen = summarize(final)['cases']
        profiles = {r['suite']: digest([r['cases'], r['workload']]) for r in final}
    else:
        seen = {r['suite'] + '::' + test: status for r in runs if r['tree'] == target
                and not r.get('replay') for test, status in r['cases'].items()}
    proofs, groups = {}, {}
    for key, row in plan['coverage'].items():
        tests = row['tests']
        reached = {test for test in tests if seen.get(test) == 'passed'}
        if complete and tests and len(reached) == len(tests):
            identity = observation_key(plan, row)
            measured = {name: profiles[name] for name in {t.partition('::')[0] for t in tests}}
            proof = previous.get(key)
            if proof and (proof['tree'] != state['initial'] or target != state['initial']
                          or proof['identity'] != identity or proof['measured'] != measured):
                proof = None
            for change in state['changes']:
                if change['decision'] != 'keep':
                    continue
                if key in change['review']:
                    reviewed = change['result']['coverage'][key]
                    proof = (dict(identity=identity, run=state['id'], change=change['change']['id'],
                                  evidence=change['review'][key]['evidence'])
                             if observation_key(plan, reviewed) == identity else None)
                elif any(t.partition('::')[0] in change['suites'] for t in tests):
                    proof = None
            if review := state['finals'][-1].get('review', {}).get(key):
                proof = dict(identity=identity, run=state['id'], change='--review', evidence=review['evidence'])
            if proof:
                proofs[key] = dict(proof, tree=target, measured=measured)
        group = groups.setdefault((row['scenario'], row['layer']), [set(), False, True])
        group[0].update(tests)
        group[1] |= bool(reached)
        group[2] &= key in proofs
    coverage = []
    for (scenario, layer), (tests, reached, reviewed) in groups.items():
        status = 'missing' if not tests else 'direct' if reviewed else 'partial' if reached else 'unknown'
        coverage.append(dict(scenario=scenario, layer=layer, status=status, tests=sorted(tests)))
    return coverage, proofs
