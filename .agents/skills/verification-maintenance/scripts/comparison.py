"""Compare measured suites, not descriptions of what a command should have run."""

from statistics import median


LAYERS = ('unit', 'integration', 'e2e', 'property', 'formal')
GOALS = {'speed': '시간 단축', 'simplify': '시험 간소화', 'repair': '결함 수정', 'coverage': '조건 보강'}
# Outcomes that a plan may approve in advance for a test that no adopted condition depends on.
EXCEPTIONS = {'skipped': '건너뜀', 'expected_failure': '예상된 실패'}

# One of these says how much a property or formal check really explored.
EXTENT = ('cases', 'states', 'proofs')
# Set by the check's own settings. The other counts depend on what a run reached before it stopped.
CONFIGURED = ('collected', 'depth_limit', 'sequence_limit', 'concurrency', 'bounds')
NAMES = ('checked_predicates', 'test_ids')
INNER = ('test_ids', 'test_cases', 'test_class_hits')
# Counts where more is stronger, with the number of names that lead to each count.
COUNTS = (dict.fromkeys((*EXTENT, 'depth', 'max_sequence', *CONFIGURED[:-1]), 0)
          | {'class_hits': 1, 'state_hits': 1, 'test_cases': 1, 'test_class_hits': 2})


def text(value):
    if not isinstance(value, str) or not value.strip() or value.strip() != value or '\n' in value:
        raise ValueError(f'앞뒤 공백 없는 한 줄이 필요합니다: {value!r}')
    return value


def ids(values):
    if not isinstance(values, list) or len({text(v) for v in values}) != len(values):
        raise ValueError('중복 없는 ID 배열이 필요합니다.')
    return values


def layer(plan, test):
    suite, sep, case = text(test).partition('::')
    if not sep or not case or suite not in plan['suites']:
        raise ValueError(f'검사 ID는 묶음::시험 형식입니다: {test}')
    return plan['suites'][suite]['layer']


def positive(value, names):
    if not names:
        return type(value) is int and value > 0
    return (isinstance(value, dict) and bool(value)
            and all(text(name) and positive(count, names - 1) for name, count in value.items()))


def validate_minimums(plan):
    minimums = plan.get('minimums', {})
    if not isinstance(minimums, dict):
        raise ValueError('minimums: 검사 ID별 최소 작업량이 필요합니다.')
    for test, limits in minimums.items():
        layer(plan, test)
        if not isinstance(limits, dict) or not limits:
            raise ValueError(f'{test}: 비어 있지 않은 최소 작업량이 필요합니다.')
        for field, value in limits.items():
            if field == 'bounds':
                text(value)
            elif field in NAMES:
                if not ids(value):
                    raise ValueError(f'{test}.{field}: 비어 있지 않은 ID 배열이 필요합니다.')
            elif field not in COUNTS or not positive(value, COUNTS[field]):
                raise ValueError(f'{test}.{field}: 알 수 없는 항목이거나 양의 정수 하한이 아닙니다.')


def required_tests(steps):
    for spec in steps.values():
        yield from spec.get('tests', ())
        yield from required_tests(spec.get('steps', {}))


def validate_exceptions(plan):
    """plan['exceptions'] maps a full ID to its approved status and reason. Mandatory evidence cannot be excused."""
    exceptions = plan.get('exceptions', {})
    if not isinstance(exceptions, dict):
        raise ValueError('exceptions: 검사 ID별 상태와 이유가 필요합니다.')
    # Regressions are already a subset of the tests of their condition.
    mandatory = {*plan.get('protected', []), *plan.get('minimums', {})}
    for row in plan['coverage'].values():
        mandatory.update(row['tests'])
    required = set(required_tests(plan.get('required', {})))
    for test, row in exceptions.items():
        layer(plan, test)
        if not isinstance(row, dict) or row.keys() != {'status', 'reason'} or row['status'] not in tuple(EXCEPTIONS):
            raise ValueError(f"{test}: status({', '.join(EXCEPTIONS)})와 reason만 지정하세요.")
        text(row['reason'])
        # Required steps name the same test without a suite prefix.
        if test in mandatory or test.partition('::')[2] in required:
            raise ValueError(f'{test}: 관찰 조건·보호·회귀·최소 작업량·필수 검사는 제외할 수 없습니다.')


def validate_coverage(plan):
    if not isinstance(plan['coverage'], dict) or not plan['coverage']:
        raise ValueError('시나리오별로 보존할 조건을 지정하세요.')
    for key, row in plan['coverage'].items():
        text(key)
        text(row['scenario'])
        text(row['observe'])
        if row['layer'] not in LAYERS or row.get('move_to', row['layer']) not in LAYERS:
            raise ValueError(f'{key}: 알 수 없는 검증 계층')
        if row.get('move_to') and (row['move_to'] not in ('unit', 'property') or row['layer'] not in ('e2e', 'integration')):
            raise ValueError(f'{key}: 계산 조합의 이관만 허용합니다.')
        if any(layer(plan, t) != row['layer'] for t in ids(row['tests'])):
            raise ValueError(f'{key}: 관찰 계층과 검사 불일치')
        if not set(ids(row.get('regressions', []))) <= set(row['tests']):
            raise ValueError(f'{key}: 회귀 검사가 조건에 연결되지 않았습니다.')
    for test in ids(plan.get('protected', [])):
        layer(plan, test)
    validate_minimums(plan)
    validate_exceptions(plan)


def facts(work):
    """Flatten one workload to {path: value}. Builds, waits and discarded inputs are costs, not coverage."""
    found = {}
    for field, value in work.items():
        if field in NAMES:
            found.update(((field, name), 1) for name in value)
        elif field == 'children':
            found.update(((field, child['kind'], child['id']), child.get('count', 0))
                         for child in value if child['kind'] not in ('build', 'wait'))
        elif isinstance(value, dict):
            for name, count in value.items():
                if isinstance(count, dict):
                    found.update(((field, name, key), number) for key, number in count.items())
                else:
                    found[field, name] = count
        else:
            found[field,] = 0 if field == 'rejected' else value
    return found


def short(path, measured, floor):
    """An unmeasured value never meets a floor. Text and unknown fields have no order, so they must be equal."""
    if measured is None:
        return True
    ordered = path[0] in COUNTS or path[0] in NAMES or path[0] == 'children'
    return measured < floor if ordered and type(measured) is type(floor) else measured != floor


def minimum_issues(plan, workload, cases):
    """Check the floors fixed in plan['minimums'] against one measured run, keyed by full suite::case IDs."""
    issues = []
    for test, limits in plan.get('minimums', {}).items():
        if cases.get(test) != 'passed':
            issues.append(f"{test}: 최소 조건을 확인할 통과 판정 없음 ({cases.get(test, '미수집')})")
        measured = facts(workload.get(test, {}))
        for path, floor in facts(limits).items():
            value = measured.get(path)
            if short(path, value, floor):
                issues.append(f"{test}: 최소 조건 미달 또는 미확인: {'.'.join(path)} "
                              f"(실측 {'미확인' if value is None else value}, 필요 {floor})")
    return issues


def unmeasured(plan, test, workload):
    """JUnit and similar reports name a property test without saying how many inputs it judged."""
    return (plan['suites'][test.partition('::')[0]]['layer'] in ('property', 'formal')
            and not workload.get(test, {}).keys() & set(EXTENT))


def allowed_floors(plan, change, test, status):
    """Floors that may replace the earlier measurement of this check. Text bounds can only change this way."""
    planned = facts(plan.get('minimums', {}).get(test, {}))
    if change['goal'] == 'simplify':
        return planned if change.get('reductions', {}).get(test, {}).get('to') == test else {}
    if change['goal'] == 'repair':
        # A failing run stops early or counts shrinking, but its settings are still the policy to keep.
        return {p: v for p, v in planned.items() if p[0] not in CONFIGURED} if status == 'failed' else {}
    return {p: v for p, v in planned.items() if p[0] == 'bounds'}


def workload_delta(plan, change, before, after):
    """Return the unexplained losses, and the changes allowed by a floor fixed before the run."""
    (left, volume), (right, next_volume) = before, after
    reductions = change.get('reductions', {})
    issues, reduced = [], []
    for test, work in volume.items():
        target = reductions.get(test, {}).get('to', test)
        old, new = facts(work), facts(next_volume.get(target, {}))
        floors = allowed_floors(plan, change, test, left.get(test))
        # A check with one inner test may be replaced under another name. Several need their own witnesses.
        renamed = None
        if target != test:
            previous = {path[1] for path in old if path[0] in INNER}
            replacements = {path[1] for path in new if path[0] in INNER}
            if len(previous) == len(replacements) == 1:
                renamed = replacements.pop()
        lost = []
        for path, value in old.items():
            key = (path[0], renamed, *path[2:]) if renamed and path[0] in INNER else path
            now = new.get(key)
            if not short(path, now, value):
                continue
            item = f"{'.'.join(path)} {value} → {'미확인' if now is None else now}"
            if path in floors and not short(path, now, floors[path]):
                reduced.append(f'{test}: {item} (사전 하한 {floors[path]})')
            else:
                lost.append(item)
        if lost:
            issues.append(f'{test}: 설명되지 않은 작업량·도달 근거 감소: ' + ', '.join(lost))
    for old, replacement in reductions.items():
        for test, measured in ((old, volume), (replacement['to'], next_volume)):
            if unmeasured(plan, test, measured):
                issues.append(f'{test}: 간소화한 형식·속성 검사의 실제 탐색·판정량 미확인')
    if change['goal'] == 'repair':
        for test, status in left.items():
            if status != 'failed' or plan['suites'][test.partition('::')[0]]['layer'] not in ('property', 'formal'):
                continue
            work = next_volume.get(test, {})
            extent = next((name for name in EXTENT if name in work or name in volume.get(test, {})), 'collected')
            if unmeasured(plan, test, next_volume):
                issues.append(f'{test}: 수정한 형식·속성 검사의 실제 탐색·판정량 미확인')
            elif extent not in plan.get('minimums', {}).get(test, {}):
                issues.append(f'{test}: 실패로 일찍 끝난 검사의 계획량을 알 수 없음 (minimums의 {extent} 필요)')
    return issues, reduced


def strengthened(test, volume, next_volume):
    """An existing check counts as an addition only when it measured more than before."""
    if test not in volume:
        return False
    old = facts(volume[test])
    return any(path[0] != 'rejected' and path[0] not in CONFIGURED and value and short(path, old.get(path), value)
               for path, value in facts(next_volume.get(test, {})).items())


def timing(before, after, goal):
    """Use a conservative separation rule rather than calling small fluctuations a win."""
    if not before or len(before) != len(after):
        return '비교 불가'
    if goal != 'speed':
        return '관측값 (속도 판정 아님)'
    if len(before) < 3:
        return '측정 부족'
    if max(after) < min(before):
        return '단축'
    if min(after) > max(before):
        return '악화'
    return '편차와 구별 불가'


def summarize(batch):
    cases, workload = {}, {}
    for run in batch:
        prefix = run['suite'] + '::'
        cases.update({prefix + k: v for k, v in run['cases'].items()})
        workload.update({prefix + k: v for k, v in run['workload'].items()})
    return {'cases': cases, 'workload': workload, 'ms': sum(r['elapsed_ms'] for r in batch)}


def propagated_failures(run):
    """Go fails the enclosing tests too. A parent with its own violation still needs a separate replay."""
    if run.get('format') != 'go':
        return set()
    parents = set()
    for case, status in run['cases'].items():
        if status == 'failed':
            while '/' in case.partition('::')[2]:
                case = case.rpartition('/')[0]
                if run['cases'].get(case) == 'failed' and case not in run.get('violations', {}):
                    parents.add(case)
    return parents


def check_outcomes(plan, run, *, partial=False, repair=False):
    """Why one suite run is not usable evidence, or None.

    Approved exceptions must keep their approved status and never count as a pass, so a run without any other
    test is rejected. `partial` allows an isolated probe to leave them out. `repair` also allows failed tests,
    for the run that shows a defect before it is fixed.
    """
    suite = run['suite']
    if (run['interruption'] or run.get('error') or run['reused']
            or run['code'] not in ((0, 1) if repair else (0,))):
        return f"{suite}: {run.get('error') or run['interruption'] or '명령 실패 또는 결과 재사용'}"
    cases = run['cases']
    approved = {}
    for test, row in plan.get('exceptions', {}).items():
        owner, _, case = test.partition('::')
        if owner == suite:
            approved[case] = row['status']
    changed = [f"{case} (승인 {status}, 실측 {cases.get(case, '미수집')})" for case, status in approved.items()
               if cases.get(case) != status and not (partial and case not in cases)]
    if changed:
        return f'{suite}: 승인한 제외와 실제 결과 불일치: ' + ', '.join(changed)
    judged = {status for case, status in cases.items() if case not in approved}
    if run['code'] and 'failed' not in judged:
        return f'{suite}: 실패한 검사가 없는 비정상 종료'
    if not judged or not judged <= ({'passed', 'failed'} if repair else {'passed'}):
        return f'{suite}: 실패·건너뜀·불안정 또는 수집 누락'
    return None


def repair_outcome(plan, run, before):
    """Only a predeclared, unchanged violation can wait for a separate repair."""
    if issue := check_outcomes(plan, run, repair=True):
        return issue
    parents = propagated_failures(run)
    for case, status in run['cases'].items():
        if status != 'failed' or case in parents:
            continue
        test = run['suite'] + '::' + case
        violation = run.get('violations', {}).get(case)
        if not violation or plan.get('known_failures', {}).get(test) != violation or before.get(test) != violation:
            return f'{test}: 다른 결함으로 분리할 수 없는 실패 또는 위반 변경'
    return None


def problem(plan, batch):
    if [r['suite'] for r in batch] != list(plan['suites']):
        return '실행 묶음 누락'
    return next(filter(None, (check_outcomes(plan, run) for run in batch)), None)


def baseline_issues(expected, observed):
    """List every difference between two runs of one suite: collected IDs, verdicts and measured workload.

    Both arguments need only `cases` and `workload`. A `suite` name in `observed` is added to each reported ID.
    """
    prefix = observed['suite'] + '::' if 'suite' in observed else ''
    left, right = expected['cases'], observed['cases']
    issues = []
    for case in sorted(left.keys() | right.keys()):
        if case not in right:
            issues.append(f'{prefix}{case}: 기준 검사 미수집')
            continue
        if case not in left:
            issues.append(f'{prefix}{case}: 기준에 없는 검사 추가')
            continue
        if left[case] != right[case]:
            issues.append(f'{prefix}{case}: 판정 변경 {left[case]} → {right[case]}')
        elif left[case] == 'failed' and expected.get('violations', {}).get(case) != observed.get('violations', {}).get(case):
            issues.append(f'{prefix}{case}: 검출한 위반 변경')
        old, new = expected['workload'].get(case, {}), observed['workload'].get(case, {})
        if old != new:
            before, after = facts(old), facts(new)
            # Discarded inputs and repeated builds are not facts, but they still show that the work differed.
            changed = ([f"{'.'.join(path)} {before.get(path, '미확인')} → {after.get(path, '미확인')}"
                        for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)]
                       or sorted(field for field in old.keys() | new.keys() if old.get(field) != new.get(field)))
            issues.append(f'{prefix}{case}: 작업량 변경: ' + ', '.join(changed))
    return issues


def coverage_delta(plan, change, left, right, issues, outstanding):
    """Retain every test witness unless its individual replacement was proved live."""
    removed = left.keys() - right.keys()
    reductions = change.get('reductions', {})
    goal = change['goal']
    if (removed or reductions) and goal != 'simplify':
        issues.append('삭제·이관은 간소화로만 처리')
    if goal == 'simplify' and not reductions:
        issues.append('검사별 간소화 근거 누락')
    if missing := removed - reductions.keys():
        issues.append('대체 근거 누락: ' + ', '.join(sorted(missing)))
    protected = set(plan.get('protected', []))
    witnesses = set()
    for row in plan['coverage'].values():
        protected.update(row.get('regressions', []))
        witnesses.update(row['tests'])
    if not protected <= left.keys() & right.keys() or protected & reductions.keys():
        issues.append('보호·회귀 검사 누락 또는 축소')
    for old, repl in reductions.items():
        if old not in witnesses or old not in left or right.get(repl['to']) != 'passed':
            issues.append(f'{old}: 원래 판정 또는 대체 검사 통과 근거 없음')
        if old in right and old != repl['to']:
            issues.append(f'{old}: 기존 검사가 여전히 수집됨')
    result = {}
    for key, row in plan['coverage'].items():
        tests = row['tests']
        if outstanding.keys() & set(tests):
            if any(left.get(t) == 'failed' and right.get(t) == 'passed' for t in tests):
                issues.append(f'{key}: 같은 관찰 조건의 결함은 분리할 수 없습니다.')
            continue
        if not set(tests) <= left.keys():
            issues.append(f'{key}: 변경 전 검사 미수집')
        new_tests = sorted({reductions.get(t, {}).get('to', t) for t in tests})
        if key in change.get('add', {}):
            new_tests = sorted(set(new_tests) | set(change['add'][key]))
        if not tests and not new_tests:
            # Preserve a declared gap while higher-priority failures are being repaired.
            result[key] = row
            continue
        if not new_tests or any(right.get(t) != 'passed' for t in new_tests):
            issues.append(f'{key}: 관찰할 검사 누락')
        layers = {layer(plan, t) for t in new_tests}
        if len(layers) != 1 or not layers <= {row['layer'], row.get('move_to')}:
            issues.append(f'{key}: 고유한 관찰 계층 누락')
        result[key] = dict(row, tests=new_tests, layer=next(iter(layers), row['layer']))
        if result[key]['layer'] != row['layer']:
            result[key].pop('move_to', None)
    return result


def evaluate(plan, change, runs):
    issues = []
    goal = change['goal']
    sides = {'before': [], 'after': []}
    measured = []
    violations = {}
    for batch in runs:
        side = batch[0]['side']
        item = summarize(batch)
        if not batch[0]['warmup']:
            measured.append(side)
            sides[side].append(item['ms'])
        fault = problem(plan, batch)
        if goal == 'repair' and side == 'before':
            actual = {run['suite'] + '::' + case: reason for run in batch
                      for case, reason in run.get('violations', {}).items() if run['cases'].get(case) == 'failed'}
            if batch is runs[0]:
                violations = actual
            elif violations != actual:
                issues.append('회차별 검출 위반 불일치')
        if fault and goal == 'repair' and [r['suite'] for r in batch] == list(plan['suites']):
            fault = next(filter(None, (check_outcomes(plan, run, repair=True) if side == 'before'
                                       else repair_outcome(plan, run, violations) for run in batch)), None)
        if fault:
            issues.append(f'{side}: {fault}')
    if measured != ['before', 'after'] * change['rounds']:
        issues.append('전후 교대 측정 미완료')
    expected = {}
    for batch in runs:
        side = batch[0]['side']
        sample = summarize(batch)
        observed = (sample['cases'], sample['workload'])
        if expected.setdefault(side, observed) != observed:
            issues.append(f'{side}: 회차별 시험 집합·작업량·결과 불일치')
    left, volume = expected.get('before', ({}, {}))
    right, next_volume = expected.get('after', ({}, {}))
    if goal == 'speed' and (left != right or volume != next_volume):
        issues.append('판정 대상·건수 또는 실제 작업량 불일치')
    exceptions = plan.get('exceptions', {})
    if goal == 'speed' and any(unmeasured(plan, test, volume) for test in left if test not in exceptions):
        issues.append('형식·속성 검사의 실제 탐색·판정량 미확인')
    outstanding = {test: reason for test, reason in violations.items() if right.get(test) == 'failed'}
    if outstanding:
        for test in outstanding:
            if volume.get(test) != next_volume.get(test):
                issues.append(f'{test}: 남은 결함의 검증 범위가 달라졌습니다.')
        plan = dict(plan, minimums={t: v for t, v in plan.get('minimums', {}).items() if t not in outstanding})
    reduced = []
    if goal != 'speed' and left and right:
        checked = left if not outstanding else {k: v for k, v in left.items() if k not in outstanding}
        losses, reduced = workload_delta(plan, change, (checked, volume), expected['after'])
        issues.extend(losses)
    for side, (cases, workload) in expected.items():
        # A repair or an addition may start below the floor; its result may not.
        if side == 'after' or goal in ('speed', 'simplify'):
            issues.extend(f'{side}: {issue}' for issue in minimum_issues(plan, workload, cases))
    if goal == 'repair' and ('failed' not in left.values() or not any(
            left.get(t) == 'failed' and right.get(t) == 'passed'
            for row in plan['coverage'].values() for t in row['tests'])):
        issues.append('같은 검사에서 수정 전 실패와 수정 후 통과를 확인할 수 없음')
    if goal == 'coverage' and not any(
            test not in plan['coverage'][key]['tests'] or strengthened(test, volume, next_volume)
            for key, tests in change.get('add', {}).items() for test in tests):
        issues.append('추가 검사의 근거 없음')
    coverage = coverage_delta(plan, change, left, right, issues, outstanding) if left and right else {}
    result = timing(sides['before'], sides['after'], goal) if not issues else '비교 불가'
    if goal == 'speed' and result != '단축':
        issues.append('속도 개선 미확인: ' + result)
    excluded = {test: row for test, row in exceptions.items() if left.get(test) == right.get(test) == row['status']}
    return dict(times=sides, before=left, after=right, coverage=coverage, reduced=reduced, exceptions=excluded,
                violations=violations, outstanding=outstanding,
                propagated=[run['suite'] + '::' + name for run in runs[0] for name in sorted(propagated_failures(run))]
                if runs and goal == 'repair' else [],
                timing=result, issues=list(dict.fromkeys(issues)))


def validate_review(result, review):
    measured = {k: v for k, v in result['coverage'].items() if v['tests']}
    if not isinstance(review, dict) or not measured or review.keys() != measured.keys():
        raise ValueError('실행한 모든 관찰 조건의 대조 결과가 필요합니다.')
    for key, row in measured.items():
        checked = review[key]
        if (checked['status'] != 'direct' or sorted(ids(checked['tests'])) != row['tests']
                or text(checked['evidence']) in ('미확인', '확인 불가', '불충분', 'unknown')):
            raise ValueError(f'{key}: 직접 대조한 검사와 판정 근거가 필요합니다.')


def cell(value):
    return str(value).replace('|', r'\|').replace('\n', ' ')


def durations(values):
    return f'{median(values):g} ({min(values)}–{max(values)}, {len(values)}회)' if values else '미측정'


def render(record, final=False, *, closed=False):
    """`final` means that --check matched the project with the accepted input. It changes only a kept candidate."""
    change, result = record['change'], record['result']
    kept = '채택 · 최종 적용 확인' if final else '중단 · 최종 적용 미확인' if closed else '채택 후보 · 최종 적용 미확인'
    state = {'open': '보류', 'defer': '보류', 'revert': '기각', 'keep': kept}[record['decision']]
    selected = change.get('suites')
    lines = [f"# 검증 비교: {record['scope']} / {change['id']}", '',
             f"**{state}** · {GOALS[change['goal']]} · {result['timing']}", '', change['change'], '',
             f"대상 파일: {', '.join(change['files'])}", '', f"판단 근거: {record['reason']}", '',
             f"기준 커밋: {record['revision']} · 환경: {record['conditions']}", '',
             '실험 원본: [comparison.json](comparison.json) · [전체 판정](../summary.md)', '']
    for item in record.get('replays', ()):
        witness, run = item['witness'], item['run']
        lines.append(f"- 재현 {item['side']} · {item['test']} · {witness['replay']['rule']} · "
                     f"입력 {witness['input_sha']} · 종료 {run['code']} · {run['path']}")
    for test, violation in result['violations'].items():
        status = '별도 수정 필요' if test in result['outstanding'] else '수정 전'
        lines.append(f'- {status} · {test} · {cell(violation)}')
    for run in record.get('red_runs', []):
        lines.append(f"- 결함 버전 회귀 확인 · {run['suite']} · {run['tree']} · {run['path']}")
    if selected:
        lines += [f"선택한 검증 묶음: {', '.join(selected)}", '']
    lines.extend(f'- {issue}' for issue in result['issues'])
    a, b = result['times']['before'], result['times']['after']
    lines += ['', '| 항목 | 변경 전 | 변경 후 |', '|---|---|---|',
              f"| 입력 지문 | {record['base']} | {record.get('target') or '미확인'} |",
              f'| 경과 ms 중앙값 (범위, 회차) | {durations(a)} | {durations(b)} |']
    for label, status in [('통과', 'passed'), ('실패', 'failed'), ('예상된 실패', 'expected_failure'),
                          ('실행 오류', 'error'), ('건너뜀', 'skipped'), ('불안정', 'flaky')]:
        counts = [list(result[k].values()).count(status) if result[k] else '미확인' for k in ('before', 'after')]
        lines.append(f'| {label} | {counts[0]} | {counts[1]} |')
    if a and b and result['timing'] != '비교 불가':
        delta = median(b) - median(a)
        lines += ['', f'대상 묶음 시간 변화: {delta:+g} ms ({100 * delta / median(a):+.1f}%)']
    lines += ['', '| 조건·관찰값 | 변경 전 | 변경 후 | 직접 대조 근거 |', '|---|---|---|---|']
    for key, row in record['coverage'].items():
        after = ', '.join(result['coverage'].get(key, {}).get('tests', []))
        review = record.get('review', {}).get(key)
        evidence = f"{review['status']} · {review['evidence']}" if review else '미확인'
        if selected and row['tests'] and not any(t.partition('::')[0] in selected for t in row['tests']):
            after = evidence = '선택 범위 밖 · 이 비교에서 미실행'
        cells = [f"{key} · {row['observe']}", ', '.join(row['tests']), after, evidence]
        lines.append('| ' + ' | '.join(cell(x or '미확인') for x in cells) + ' |')
    for old, replacement in change.get('reductions', {}).items():
        lines += ['', f"- {old} → {replacement['to']}: {replacement['reason']}"]
    if excluded := result.get('exceptions'):
        lines += ['', '전후 동일한 승인된 제외 (통과 아님):', '',
                  *(f"- {test}: {EXCEPTIONS[row['status']]} · {row['reason']}" for test, row in excluded.items())]
    if reduced := result.get('reduced'):  # Absent in a run that started with an older version of this tool.
        lines += ['', '계획의 사전 하한으로 허용한 작업량 변경:', '', *(f'- {item}' for item in reduced)]
    return '\n'.join(lines) + '\n'
