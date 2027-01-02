"""Compare one verification maintenance record with earlier records. Pure functions without file access or execution."""

from datetime import datetime, timedelta
from statistics import median

from comparison import timing


KINDS = {'failure': '실패·반례', 'gap': '검증 누락', 'cost': '반복 비용'}
LAYERS = {'unit': '단위', 'integration': '통합', 'e2e': 'E2E', 'property': '속성', 'formal': '형식'}
COVERAGE = {'direct': '직접 확인', 'partial': '일부 확인', 'missing': '없음', 'unknown': '미확인'}
MODES = {'first': '첫 실행', 'retry': '재시도', 'isolated': '단독', 'suite': '묶음'}
OUTCOMES = {'passed': '통과', 'failed': '실패', 'error': '실행 오류', 'expected_failure': '예상된 실패',
            'skipped': '건너뜀', 'flaky': '불안정'}
DEFECTS = {'open': '미해결', 'verified_in_trial': '미해결: 격리 사본에서만 수정 확인', 'fixed': '수정 완료',
           'reopened': '미해결: 수정 뒤 재발'}
FAILURES = ('failed', 'flaky')
# An infrastructure error says nothing about the product, but a test that could not be judged is not cleared either.
PROBLEMS = (*FAILURES, 'error')
MIN_SAMPLES = 3

RECORD = dict(id=str, environment=str, started=str, elapsed_ms=int, command_ms=int)
ROWS = {
    'candidates': dict(id=str, kind=KINDS, fingerprint=str, status=('open', 'defer', 'done'), reason=str),
    'coverage': dict(scenario=str, layer=LAYERS, status=COVERAGE, tests=list),
    'observations': dict(test=str, mode=MODES, status=OUTCOMES),
    'defects': dict(id=str, test=str, status=DEFECTS, repro=str),
    'measurements': dict(id=str, workload=str, before_ms=int, after_ms=int, accepted=bool),
}
# A candidate has either every cost or none; a partly known cost cannot be ranked.
COSTS = dict(frequency=int, wall_ms=int, setup_ms=int, critical_ms=int)
# Absent evidence stays absent: estimates and trends that need it are reported as unavailable.
OPTIONAL = {'candidates': dict(tests=list),
            'measurements': dict(goal=('speed', 'simplify'), frequency=int, investment_ms=int, resumed=bool)}
# Overhead outside the compared commands. The parts do not overlap each other or investment_ms, so they can be added.
OPERATING = {'copy_ms': '사본 준비', 'snapshot_ms': '입력 대조', 'verify_ms': '원본 재검사', 'write_ms': '보고서·저널 기록',
             'history_ms': '이력 조회', 'parse_ms': '결과 수집'}
UNIQUE = {'candidates': ('id',), 'coverage': ('scenario', 'layer'), 'defects': ('id',),
          'measurements': ('id', 'workload')}
EXPECTED = {str: '비어 있지 않은 문자열', int: '0 이상의 정수', bool: 'true 또는 false', list: '문자열 배열'}


def filled(value):
    return isinstance(value, str) and bool(value.strip())


def valid(spec, value):
    if spec is str:
        return filled(value)
    if spec is int:
        return type(value) is int and value >= 0
    if spec is bool:
        return type(value) is bool
    if spec is list:
        return isinstance(value, list) and all(map(filled, value))
    return isinstance(value, str) and value in spec


def check_fields(name, spec, row):
    if not isinstance(row, dict):
        raise ValueError(f'{name}: 객체가 필요합니다.')
    for key, expected in spec.items():
        if key not in row:
            raise ValueError(f'{name}.{key}: 필수 항목이 없습니다.')
        if not valid(expected, row[key]):
            wanted = EXPECTED[expected] if isinstance(expected, type) else ' | '.join(expected)
            raise ValueError(f'{name}.{key}: {wanted} 값이 필요합니다.')


def check_meaning(name, group, row):
    if group == 'candidates' and COSTS.keys() & row.keys():
        check_fields(name, COSTS, row)
        if max(row['setup_ms'], row['critical_ms']) > row['wall_ms']:
            raise ValueError(f'{name}: setup_ms와 critical_ms는 wall_ms의 일부여야 합니다.')
    if group == 'coverage' and row['status'] != 'unknown' and bool(row['tests']) != (row['status'] != 'missing'):
        raise ValueError(f'{name}: direct·partial에는 시험 ID가 필요하고 missing에는 쓸 수 없습니다.')
    if group == 'measurements' and not (row['before_ms'] and row['after_ms']):
        raise ValueError(f'{name}: before_ms와 after_ms는 양의 정수여야 합니다.')
    if group == 'measurements':
        for side in ('before', 'after'):
            samples = row.get(f'{side}_samples')
            if f'{side}_samples' in row and (
                    not isinstance(samples, list) or not samples or any(type(v) is not int or v <= 0 for v in samples)
                    or round(median(samples)) != row[f'{side}_ms']):
                raise ValueError(f'{name}.{side}_samples: 중앙값이 {side}_ms와 같은 양의 정수 배열이 필요합니다.')
        operating = row.get('operating_ms', {})
        if not isinstance(operating, dict) or operating.keys() - OPERATING.keys() or any(
                type(value) not in (int, float) or not 0 <= value < float('inf') for value in operating.values()):
            raise ValueError(f'{name}.operating_ms: {" | ".join(OPERATING)}별 0 이상의 수가 필요합니다. '
                             '측정하지 못한 항목은 생략하세요.')


def check_record(name, record):
    check_fields(name, RECORD, record)
    try:
        started = datetime.fromisoformat(record['started'])
    except ValueError:
        started = None
    if not started or started.utcoffset() != timedelta(0):
        raise ValueError(f'{name}.started: UTC 시간대를 포함한 ISO 8601 시각이 필요합니다.')
    if 'conditions' in record:
        if not isinstance(record['conditions'], dict):
            raise ValueError(f'{name}.conditions: 조건별 객체가 필요합니다.')
        for key, row in record['conditions'].items():
            check_fields(f'{name}.conditions[{key}]', dict(tests=list), row)
    for group, spec in ROWS.items():
        rows = record.get(group)
        if not isinstance(rows, list):
            raise ValueError(f'{name}.{group}: 배열이 필요합니다.')
        seen = set()
        for index, row in enumerate(rows):
            where = f'{name}.{group}[{index}]'
            check_fields(where, spec, row)
            check_fields(where, {key: value for key, value in OPTIONAL.get(group, {}).items() if key in row}, row)
            check_meaning(where, group, row)
            # Rejected attempts may repeat an ID; only one accepted result can represent a run.
            if group not in UNIQUE or (group == 'measurements' and not row['accepted']):
                continue
            key = tuple(row[field] for field in UNIQUE[group])
            if key in seen:
                raise ValueError(f'{where}: 중복된 항목입니다: {" / ".join(key)}')
            seen.add(key)
    return started


def check_records(current, history):
    if not isinstance(history, list):
        raise ValueError('history: 배열이 필요합니다.')
    previous, seen = None, set()
    for name, record in [*((f'history[{i}]', r) for i, r in enumerate(history)), ('current', current)]:
        started = check_record(name, record)
        if previous and started < previous:
            raise ValueError(f'{name}.started: 기록은 오래된 순서여야 합니다.')
        if record['id'] in seen:
            raise ValueError(f'{name}.id: 중복된 실행입니다: {record["id"]}')
        previous = started
        seen.add(record['id'])


def link_evidence(records):
    """Return a function that lists what the tests of a candidate have proven; None means that it is unknown."""
    completed = [record for record in records[:-1] if record.get('complete')]
    detectors = {}
    for record in completed:
        for row in record['defects']:
            # Only a counterexample that failed before the fix and passed after it shows that the test detects a defect.
            if row['status'] == 'fixed' and row.get('replay'):
                detectors.setdefault(row['id'], set()).update((row['test'], row['replay']['regression']))
    conditions = records[-1].get('conditions')

    def evidence(candidate):
        tests = set(candidate.get('tests', ()))
        defects = unique = None
        if tests and completed:
            defects = sorted(name for name, linked in detectors.items() if linked & tests)
        if tests and conditions is not None:
            unique = sorted(key for key, row in conditions.items() if row['tests'] and tests.issuperset(row['tests']))
        return dict(confirmed_defects=defects, unique_conditions=unique)

    return evidence


def explain_rank(row):
    def proven(label, names, cost, unknown):
        if names is None:
            return f'{label} 미확인: {unknown}'
        if not names:
            return f'{label} 없음'
        listed = ', '.join(names[:3]) + (f' 외 {len(names) - 3}개' if len(names) > 3 else '')
        return f'{label} {len(names)}개({listed})' + (f', 1개당 하루 실행 {cost:,} ms' if cost is not None else '')

    wall = row['daily_wall_ms']
    spent = '하루 실행 비용 미확인' if wall is None else f'하루 실행 {wall:,} ms'
    if not row['tests']:
        return ['연결된 시험 기록이 없어 결함 검출과 고유 조건 미확인', spent]
    return [proven('수정 전후 재현으로 확인한 결함', row['confirmed_defects'], row['daily_ms_per_defect'],
                   '완료한 이전 실행 없음'),
            proven('이 후보의 시험만 연결된 조건', row['unique_conditions'], row['daily_ms_per_condition'],
                   '조건 기록 없음'), spent]


def rank_candidates(records):
    held = {}
    for record in records:
        reopened = set()
        for row in record['candidates']:
            name, status = row['id'], row['status']
            before = held.pop(name, None)
            same = bool(before) and before['fingerprint'] == row['fingerprint']
            if status == 'defer' or (status == 'open' and same):
                # An unchanged item supplied again as open keeps the original reason for the deferral.
                held[name] = dict(id=name, kind=row['kind'], fingerprint=row['fingerprint'],
                                  basis=row.get('basis') or (before.get('basis') if same else None),
                                  reason=row['reason'] if status == 'defer' else before['reason'],
                                  count=(before['count'] + 1 if same else 1) + row.get('repeats', 0),
                                  since=before['since'] if same else record['id'],
                                  changed=bool(before) and not same)
            elif status == 'open' and before:
                reopened.add(name)

    evidence = link_evidence(records)
    submitted = {row['id'] for row in records[-1]['candidates']}
    deferrals = [row | dict(carried=name not in submitted) for name, row in held.items()]
    ranked = []
    for row in records[-1]['candidates']:
        if row['status'] == 'open' and row['id'] not in held:
            known = 'frequency' in row
            wall = row['frequency'] * row['wall_ms'] if known else None
            proven = evidence(row)
            defects, unique = proven['confirmed_defects'], proven['unique_conditions']
            item = {key: row.get(key) for key in ROWS['candidates'] | COSTS | OPTIONAL['candidates']} | proven | dict(
                daily_critical_ms=row['frequency'] * row['critical_ms'] if known else None, daily_wall_ms=wall,
                daily_ms_per_defect=round(wall / len(defects)) if wall and defects else None,
                daily_ms_per_condition=round(wall / len(unique)) if wall and unique else None,
                reopened=row['id'] in reopened)
            ranked.append(item | dict(rationale=explain_rank(item)))
    order = list(KINDS)

    def priority(row):
        # Unknown cost or evidence never outranks a known one of the same kind.
        costs = (0, 0, 0, 0) if row['frequency'] is None else (
            -row['daily_critical_ms'], -row['daily_wall_ms'], -(row['setup_ms'] * row['frequency']), -row['frequency'])
        costs = row['frequency'] is None, *costs
        proven = [value for names in (row['confirmed_defects'], row['unique_conditions'])
                  for value in (names is None, -len(names or ()))]
        # Risk decides which failure or gap comes first; a cost candidate exists only to save time.
        keys = (*costs, *proven) if row['kind'] == 'cost' else (*proven, *costs)
        return order.index(row['kind']), *keys, row['id']

    return sorted(ranked, key=priority), deferrals


def compare_coverage(current, peers):
    scenarios = {}
    for row in current['coverage']:
        scenarios.setdefault(row['scenario'], {})[row['layer']] = dict(status=row['status'], tests=row['tests'])
    changes = []
    base = next((record for record in reversed(peers) if record.get('complete') and record['coverage']), None)
    if base and current['coverage']:
        old, new = ({(row['scenario'], row['layer']): row for row in record['coverage']} for record in (base, current))
        for key in old | new:
            left, right = old.get(key), new.get(key)
            before, after = (row['status'] if row else None for row in (left, right))
            kept = right['tests'] if right else []
            removed = [test for test in left['tests'] if test not in kept] if left else []
            if before != after or removed:
                changes.append(dict(scenario=key[0], layer=key[1], before=before, after=after, removed_tests=removed,
                                    compared_to=base['id']))
    return [dict(scenario=name, layers=layers) for name, layers in scenarios.items()], changes


def group_observations(record):
    grouped = {}
    for row in record['observations']:
        observed = dict(mode=row['mode'], status=row['status'])
        if 'tree' in row:
            observed['tree'] = row['tree']
        grouped.setdefault(row['test'], []).append(observed)
    return grouped


def judge(observations):
    # Failure before a fix and success on changed inputs are not a flaky retry.
    groups = {}
    for row in observations:
        groups.setdefault(row.get('tree'), []).append(row)
    if len(groups) > 1:
        verdicts = {key: judge(rows) for key, rows in groups.items()}
        return 'flaky' if 'flaky' in verdicts.values() else verdicts[observations[-1].get('tree')]
    statuses = {row['status'] for row in observations}
    # A passing retry without its first result still means that an earlier attempt did not pass.
    lost_first = observations[0]['mode'] == 'retry' and 'passed' in statuses
    if 'flaky' in statuses or ('passed' in statuses and statuses & {'failed', 'expected_failure'}) or lost_first:
        return 'flaky'
    # An error next to a pass is not an unstable test, and the pass does not clear it.
    return next(status for status in ('failed', 'error', 'expected_failure', 'skipped', 'passed') if status in statuses)


def track_tests(current, peers):
    previous, unstable = {}, {}
    for record in peers:
        for test, observations in group_observations(record).items():
            verdict = judge(observations)
            previous[test] = dict(run=record['id'], verdict=verdict)
            if verdict == 'flaky':
                unstable.setdefault(test, []).append(record['id'])
    observed = group_observations(current)
    missing = {test: [] for test, last in previous.items() if last['verdict'] in PROBLEMS and test not in observed}
    rows = []
    for test, observations in (observed | missing).items():
        failure = next((dict(position=position, mode=row['mode']) for position, row in enumerate(observations, 1)
                        if row['status'] in FAILURES), None)
        rows.append(dict(test=test, verdict=judge(observations) if observations else 'unobserved',
                         first_failure=failure, observations=observations, previous=previous.get(test),
                         unstable_runs=unstable.get(test, [])))
    return rows


def defect_action(defect, test, run):
    verdict = test['verdict'] if test else 'unobserved'
    if defect['status'] == 'fixed':
        # A failure recorded before a fix in the same run is not a recurrence.
        failing = (*FAILURES, 'expected_failure')
        recurred = verdict in failing and (defect['events'][-1]['run'] != run
                                           or test['observations'][-1]['status'] in failing)
        return '수정 완료 뒤 실패 기록 있음: 재발 여부 확인 후 reopened로 기록' if recurred else None
    if defect['status'] == 'verified_in_trial':
        if defect['updated'] == run:
            return '원본에 반영한 뒤 --finish와 --check로 확인'
        return '이전 실행의 사본에서만 확인됨: 현재 입력에서 재현 명령 실행'
    if verdict == 'error':
        return '실행 오류로 시험을 판정하지 못함: 실행 환경을 복구한 뒤 재현 명령 실행'
    if verdict == 'expected_failure':
        return '예상된 실패는 통과가 아님: 원인을 고치고 예상 실패 표시를 제거한 뒤 확인'
    if verdict in FAILURES:
        return '원인을 고친 뒤 재현 명령과 연결된 시험을 다시 확인'
    if verdict == 'passed':
        return '시험은 통과: 재현 명령으로 수정 여부를 확인하고 상태 갱신'
    return '이번에 시험 결과를 확인하지 못함: 재현 명령 실행'


def track_defects(records, tests):
    known = {}
    for record in records:
        for row in record['defects']:
            fields = {key: row[key] for key in ROWS['defects']}
            old = known.get(row['id'])
            events = old['events'] if old else []
            if not old or any(old[key] != value for key, value in fields.items()):
                events.append(dict(run=record['id'], test=row['test'], status=row['status'], repro=row['repro']))
            if 'replay' in row:
                fields['replay'] = row['replay']
            known[row['id']] = fields | dict(updated=record['id'], events=events)
    run = records[-1]['id']
    by_test = {row['test']: row for row in tests}
    for defect in known.values():
        test = by_test.get(defect['test'])
        defect.update(since=defect['events'][0]['run'], carried=defect['updated'] != run,
                      reopened=defect['status'] == 'reopened' or (
                          defect['status'] != 'fixed' and any(e['status'] == 'fixed' for e in defect['events'])),
                      verdict=test['verdict'] if test else 'unobserved', action=defect_action(defect, test, run))
    return list(known.values())


def shortened(row):
    return timing(row.get('before_samples', []), row.get('after_samples', []), row.get('goal')) == '단축'


def compare_samples(reference, samples):
    """Call a difference only when repeated samples of the same work do not overlap."""
    if min(len(reference), len(samples)) < MIN_SAMPLES:
        return 'insufficient'
    if min(samples) > max(reference):
        return 'regressed'
    return 'faster' if max(samples) < min(reference) else 'held'


def track_measurements(current, peers):
    found = {}
    for record in [*peers, current]:
        for row in record['measurements']:
            if row['accepted']:
                found.setdefault((row['workload'], row['id']), []).append(dict(
                    run=record['id'], before_ms=row['before_ms'], after_ms=row['after_ms'],
                    change_ms=row['after_ms'] - row['before_ms'] if shortened(row) else None,
                    before_samples=row.get('before_samples', []), after_samples=row.get('after_samples', [])))
    trends = []
    for (workload, name), points in found.items():
        latest = points[-1]
        difference = None
        if latest['run'] != current['id']:
            status = 'unchecked'
        elif len(points) == 1:
            status = 'new'
        else:
            # Today's baseline should still be as fast as the last accepted result.
            status = compare_samples(points[-2]['after_samples'], latest['before_samples'])
            if status in ('regressed', 'faster'):
                difference = latest['before_ms'] - points[-2]['after_ms']
        trends.append(dict(id=name, workload=workload, status=status, change_ms=latest['change_ms'],
                           since_previous_ms=difference, points=points))
    return trends


def track_final_samples(records):
    """List whole-suite runs of equal work; one sample per run never judges an individual change."""
    sample = records[-1].get('final_sample')
    if not sample:
        return []
    return [dict(run=r['id'], elapsed_ms=r['final_sample']['elapsed_ms']) for r in records
            if r.get('final_sample') and r['final_sample']['workload'] == sample['workload']]


def estimate_savings(current):
    """Estimate daily wall time saved by each speed change accepted in this run, and when it repays its cost.

    `payback_days` covers only the compared commands. `operating_payback_days` adds the overhead around them and
    exists only when every part was measured: a missing part is unknown, not free.
    """
    savings = []
    for row in current['measurements']:
        if not row['accepted']:
            continue
        frequency, investment = row.get('frequency'), row.get('investment_ms')
        resumed, operating = row.get('resumed', False), dict(row.get('operating_ms', {}))
        missing = [key for key in OPERATING if key not in operating]
        if not investment:
            missing.append('investment_ms')
        status = 'resumed' if resumed else 'missing' if not operating else 'partial' if missing else 'measured'
        total = investment + sum(operating.values()) if status == 'measured' else None
        reason = saved = daily = payback = None
        if row.get('goal') != 'speed':
            reason = '속도 개선으로 측정하지 않음'
        elif not shortened(row):
            reason = '반복 측정에서 단축을 확인하지 못함'
        else:
            saved = row['before_ms'] - row['after_ms']
            if frequency:
                daily = saved * frequency
                payback = investment / daily if investment and not resumed else None
            else:
                reason = '같은 범위의 하루 실행 횟수가 없거나 0회'
        savings.append(dict(id=row['id'], workload=row['workload'], saved_ms=saved, frequency=frequency,
                            daily_saved_ms=daily, investment_ms=investment, payback_days=payback, reason=reason,
                            operating_status=status, operating_ms=operating, operating_missing=missing,
                            operating_total_ms=total,
                            operating_payback_days=total / daily if daily and total is not None else None))
    return savings


def analyze(current, history):
    """Return a JSON-serializable analysis; history is ordered from oldest to newest and excludes current."""
    check_records(current, history)
    records = [*history, current]
    # Decisions and defects apply everywhere; results and timings are comparable only in the same environment.
    peers = [record for record in history if record['environment'] == current['environment']]
    candidates, deferrals = rank_candidates(records)
    coverage, changes = compare_coverage(current, peers)
    tests = track_tests(current, peers)
    defects = track_defects(records, tests)
    return dict(
        run=current['id'], environment=current['environment'], started=current['started'],
        compared_runs=len(peers), other_environment_runs=len(history) - len(peers),
        candidates=candidates, deferred=[row['id'] for row in deferrals], deferrals=deferrals,
        coverage=coverage, coverage_changes=changes,
        flaky=[row['test'] for row in tests if row['verdict'] == 'flaky'],
        errors=[row['test'] for row in tests if row['verdict'] == 'error'], tests=tests,
        unresolved=[row['id'] for row in defects if row['status'] != 'fixed'], defects=defects,
        measurements=track_measurements(current, peers), savings=estimate_savings(current),
        final_samples=track_final_samples([*peers, current]),
        rejected_measurements=[row['id'] for row in current['measurements'] if not row['accepted']],
        costs=[dict(run=record['id'], elapsed_ms=record['elapsed_ms'], command_ms=record['command_ms'])
               for record in [*peers, current]])


