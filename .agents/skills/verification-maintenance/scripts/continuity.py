"""Keep a suite's last observed work across experiments, without treating a past pass as a fresh one."""

from comparison import baseline_issues, summarize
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
    """Unselected suites retain their reference. A rejected trial never becomes the next reference."""
    expected = {}
    for run in state.get('baselines', ()):
        if not run.get('error') and not run['interruption'] and not run['reused']:
            expected[run['suite']] = run
    for change in state['changes']:
        if change['decision'] == 'keep':
            for run in change['runs'][-1]:
                expected[run['suite']] = run
    return expected


def check_continuity(expected, runs):
    for run in runs:
        name = run['suite']
        if name in expected and (issues := baseline_issues(expected[name], run)):
            raise ValueError(f'{name}: 직전 검증과 검사 집합·판정·작업량 불일치: ' + '; '.join(issues))


def observations(runs):
    return [dict(test=r['suite'] + '::' + key, mode=r.get('mode', 'suite'), status=status, tree=r['tree'])
            for r in runs if not r.get('replay') for key, status in r['cases'].items()]


def check_stability(runs, target):
    # Judge only observations of this exact input, using the same ordering and rules as the report.
    grouped = group_observations({'observations': observations(r for r in runs if r['tree'] == target)})
    unstable = [test for test, rows in grouped.items() if judge(rows) == 'flaky']
    if unstable:
        raise ValueError('첫 실행 누락 또는 불안정 시험: ' + ', '.join(unstable))


def observation_key(plan, row):
    tests = sorted(row['tests'])
    suites = {test.partition('::')[0] for test in tests}
    return digest([dict(row, tests=tests), {name: plan['suites'][name] for name in suites},
                   sorted(set(tests) & set(plan.get('protected', ()))),
                   {t: plan.get('minimums', {}).get(t) for t in tests}])


def coverage_status(state, plan, runs, target, previous):
    """An attestation binds the review, not the outcome. Every current witness still has to pass."""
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
            if proof and (proof['tree'] != state['initial'] or proof['identity'] != identity
                          or proof['measured'] != measured):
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
