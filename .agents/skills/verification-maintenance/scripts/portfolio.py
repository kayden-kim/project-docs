"""Compare one verification maintenance record with earlier records. Pure functions without file access or execution."""

from datetime import datetime, timedelta
from itertools import groupby
import re

from comparison import cell as text


KINDS = {'failure': '실패·반례', 'gap': '검증 누락', 'cost': '반복 비용'}
LAYERS = {'unit': '단위', 'integration': '통합', 'e2e': 'E2E', 'property': '속성', 'formal': '형식'}
COVERAGE = {'direct': '직접 확인', 'partial': '일부 확인', 'missing': '없음', 'unknown': '미확인'}
MODES = {'first': '첫 실행', 'retry': '재시도', 'isolated': '단독', 'suite': '묶음'}
OUTCOMES = {'passed': '통과', 'failed': '실패', 'skipped': '건너뜀', 'flaky': '불안정'}
VERDICTS = OUTCOMES | {'skipped': '건너뜀 포함', 'unobserved': '이번 기록 없음'}
TRENDS = {'new': '첫 측정', 'held': '유지', 'regressed': '회귀 의심', 'unchecked': '이번에 재측정하지 않음'}
PROBLEMS = ('failed', 'flaky')

RECORD = dict(id=str, environment=str, started=str, elapsed_ms=int, command_ms=int)
ROWS = {
    'candidates': dict(id=str, kind=KINDS, fingerprint=str, status=('open', 'defer', 'done'), reason=str,
                       frequency=int, wall_ms=int, setup_ms=int, critical_ms=int),
    'coverage': dict(scenario=str, layer=LAYERS, status=COVERAGE, tests=list),
    'observations': dict(test=str, mode=MODES, status=OUTCOMES),
    'defects': dict(id=str, test=str, status=('open', 'fixed'), repro=str),
    'measurements': dict(id=str, workload=str, before_ms=int, after_ms=int, accepted=bool),
}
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
    if group == 'candidates' and max(row['setup_ms'], row['critical_ms']) > row['wall_ms']:
        raise ValueError(f'{name}: setup_ms와 critical_ms는 wall_ms의 일부여야 합니다.')
    if group == 'coverage' and row['status'] != 'unknown' and bool(row['tests']) != (row['status'] != 'missing'):
        raise ValueError(f'{name}: direct·partial에는 시험 ID가 필요하고 missing에는 쓸 수 없습니다.')
    if group == 'measurements' and not (row['before_ms'] and row['after_ms']):
        raise ValueError(f'{name}: before_ms와 after_ms는 양의 정수여야 합니다.')


def check_record(name, record):
    check_fields(name, RECORD, record)
    try:
        started = datetime.fromisoformat(record['started'])
    except ValueError:
        started = None
    if not started or started.utcoffset() != timedelta(0):
        raise ValueError(f'{name}.started: UTC 시간대를 포함한 ISO 8601 시각이 필요합니다.')
    for group, spec in ROWS.items():
        rows = record.get(group)
        if not isinstance(rows, list):
            raise ValueError(f'{name}.{group}: 배열이 필요합니다.')
        seen = set()
        for index, row in enumerate(rows):
            where = f'{name}.{group}[{index}]'
            check_fields(where, spec, row)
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
                                  reason=row['reason'] if status == 'defer' else before['reason'],
                                  count=before['count'] + 1 if same else 1,
                                  since=before['since'] if same else record['id'],
                                  changed=bool(before) and not same)
            elif status == 'open' and before:
                reopened.add(name)

    ranked, deferrals = [], []
    for row in records[-1]['candidates']:
        if row['id'] in held:
            deferrals.append(held[row['id']])
        elif row['status'] == 'open':
            ranked.append({key: row[key] for key in ROWS['candidates']} | dict(
                daily_critical_ms=row['frequency'] * row['critical_ms'],
                daily_wall_ms=row['frequency'] * row['wall_ms'], reopened=row['id'] in reopened))
    order = list(KINDS)
    ranked.sort(key=lambda row: (order.index(row['kind']), -row['daily_critical_ms'], -row['daily_wall_ms'],
                                 -(row['setup_ms'] * row['frequency']), -row['frequency'], row['id']))
    return ranked, deferrals


def compare_coverage(current, peers):
    scenarios = {}
    for row in current['coverage']:
        scenarios.setdefault(row['scenario'], {})[row['layer']] = dict(status=row['status'], tests=row['tests'])
    changes = []
    base = next((record for record in reversed(peers) if record['coverage']), None)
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
    if 'flaky' in statuses or {'passed', 'failed'} <= statuses or lost_first:
        return 'flaky'
    return next(status for status in ('failed', 'skipped', 'passed') if status in statuses)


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
                        if row['status'] in PROBLEMS), None)
        rows.append(dict(test=test, verdict=judge(observations) if observations else 'unobserved',
                         first_failure=failure, observations=observations, previous=previous.get(test),
                         unstable_runs=unstable.get(test, [])))
    return rows


def defect_action(defect, test, run):
    verdict = test['verdict'] if test else 'unobserved'
    if defect['status'] == 'fixed':
        # A failure recorded before a fix in the same run is not a recurrence.
        recurred = verdict in PROBLEMS and (defect['events'][-1]['run'] != run
                                            or test['observations'][-1]['status'] in PROBLEMS)
        return '수정 완료 뒤 실패 기록 있음: 재발 여부 확인' if recurred else None
    if verdict in PROBLEMS:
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
            known[row['id']] = fields | dict(updated=record['id'], events=events)
    run = records[-1]['id']
    by_test = {row['test']: row for row in tests}
    for defect in known.values():
        test = by_test.get(defect['test'])
        defect.update(since=defect['events'][0]['run'], carried=defect['updated'] != run,
                      reopened=defect['status'] == 'open' and any(e['status'] == 'fixed' for e in defect['events']),
                      verdict=test['verdict'] if test else 'unobserved', action=defect_action(defect, test, run))
    return list(known.values())


def track_measurements(current, peers):
    found = {}
    for record in [*peers, current]:
        for row in record['measurements']:
            if row['accepted']:
                found.setdefault((row['workload'], row['id']), []).append(
                    dict(run=record['id'], before_ms=row['before_ms'], after_ms=row['after_ms']))
    trends = []
    for (workload, name), points in found.items():
        latest = points[-1]
        regression = None
        if latest['run'] != current['id']:
            status = 'unchecked'
        elif len(points) == 1:
            status = 'new'
        else:
            regression = latest['before_ms'] - points[-2]['after_ms']
            status = 'regressed' if regression > 0 else 'held'
        trends.append(dict(id=name, workload=workload, status=status, change_ms=latest['after_ms'] - latest['before_ms'],
                           since_previous_ms=regression, points=points))
    return trends


def recheck(records, measurements):
    sample = records[-1].get('final_sample')
    if not sample:
        return []
    comparable = [dict(run=r['id'], elapsed_ms=r['final_sample']['elapsed_ms']) for r in records
                  if r.get('final_sample') and r['final_sample']['workload'] == sample['workload']]
    for previous in measurements:
        if previous['status'] == 'unchecked' and previous['workload'] == sample['workload']:
            previous['since_previous_ms'] = sample['elapsed_ms'] - previous['points'][-1]['after_ms']
            previous['status'] = 'regressed' if previous['since_previous_ms'] > 0 else 'held'
    return comparable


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
    trends = track_measurements(current, peers)
    samples = recheck([*peers, current], trends)
    return dict(
        run=current['id'], environment=current['environment'], started=current['started'],
        compared_runs=len(peers), other_environment_runs=len(history) - len(peers),
        candidates=candidates, deferred=[row['id'] for row in deferrals], deferrals=deferrals,
        coverage=coverage, coverage_changes=changes,
        flaky=[row['test'] for row in tests if row['verdict'] == 'flaky'], tests=tests,
        unresolved=[row['id'] for row in defects if row['status'] == 'open'], defects=defects,
        measurements=trends, final_samples=samples,
        rejected_measurements=[row['id'] for row in current['measurements'] if not row['accepted']],
        costs=[dict(run=record['id'], elapsed_ms=record['elapsed_ms'], command_ms=record['command_ms'])
               for record in [*peers, current]])


def table(headers, rows):
    return ['| ' + ' | '.join(row) + ' |' for row in (headers, ['---'] * len(headers), *rows)]


def sequence(observations):
    if not observations:
        return '기록 없음'
    steps = []
    for (mode, status), group in groupby(observations, key=lambda row: (row['mode'], row['status'])):
        count = sum(1 for _ in group)
        steps.append(f'{MODES[mode]} {OUTCOMES[status]}' + (f' ×{count}' if count > 1 else ''))
    return ('첫 결과 누락 → ' if observations[0]['mode'] == 'retry' else '') + ' → '.join(steps)


def candidate_lines(data):
    lines = ['## 다음 후보', '']
    if data['candidates']:
        rows = [[str(index), KINDS[row['kind']], text(row['id']),
                 text(row['reason']) + (' (보류 뒤 조건 변경)' if row['reopened'] else ''), f"{row['frequency']:,}",
                 f"{row['daily_critical_ms']:,}", f"{row['daily_wall_ms']:,}", f"{row['setup_ms']:,}"]
                for index, row in enumerate(data['candidates'], 1)]
        lines += table(['순서', '종류', 'ID', '이유', '하루 횟수', '하루 완료 지연 ms', '하루 실행 ms', '회당 준비 ms'], rows)
        lines += ['', '완료 지연과 준비 시간은 실행 시간에 포함된 값이다. 서로 더하지 않는다.']
    else:
        lines.append('새로 진행할 후보가 없다.')
    lines += ['', '## 보류한 후보', '']
    if not data['deferrals']:
        return [*lines, '없음']
    rows = []
    for row in data['deferrals']:
        note = '조건이 바뀜: 보류를 유지할지 확인' if row['changed'] else '반복 보류' if row['count'] > 1 else '이번에 보류'
        rows.append([text(row['id']), KINDS[row['kind']], text(row['reason']), str(row['count']),
                     text(row['since']), note])
    return lines + table(['ID', '종류', '보류 이유', '같은 조건의 보류 횟수', '처음 보류한 실행', '상태'], rows)


def coverage_lines(data):
    lines = ['## 시나리오별 검증 범위', '']
    if not data['coverage']:
        return [*lines, '이번 실행에 검증 범위 기록이 없다. 누락이 없다는 뜻은 아니다.']
    rows = []
    for row in data['coverage']:
        cells = [text(row['scenario'])]
        for layer in LAYERS:
            entry = row['layers'].get(layer)
            tests = ', '.join(map(text, entry['tests'])) if entry else ''
            cells.append((COVERAGE[entry['status']] + (f': {tests}' if tests else '')) if entry else '기록 없음')
        rows.append(cells)
    lines += table(['시나리오', *LAYERS.values()], rows)
    if data['coverage_changes']:
        lines += ['', f"비교 기준: {text(data['coverage_changes'][0]['compared_to'])}", '']
        lines += table(['시나리오', '계층', '이전', '이번', '빠진 시험'], [
            [text(row['scenario']), LAYERS[row['layer']],
             *(COVERAGE[row[side]] if row[side] else '기록 없음' for side in ('before', 'after')),
             ', '.join(map(text, row['removed_tests'])) or '없음'] for row in data['coverage_changes']])
    return lines


def test_lines(data):
    lines = ['## 실패하거나 불안정한 시험', '']
    shown = [row for row in data['tests'] if row['verdict'] != 'passed'
             or (row['previous'] and row['previous']['verdict'] in PROBLEMS)]
    if shown:
        rows = []
        for row in shown:
            last = row['previous']
            rows.append([text(row['test']), VERDICTS[row['verdict']], sequence(row['observations']),
                         f"{text(last['run'])}: {VERDICTS[last['verdict']]}" if last else '기록 없음',
                         str(len(row['unstable_runs']))])
        lines += table(['시험', '판정', '이번 관찰 순서', '직전 결과', '이전에 불안정했던 실행 수'], rows)
    elif data['tests']:
        lines.append('이번에 관찰한 시험에서는 확인되지 않았다.')
    else:
        lines.append('이번 실행에 시험 관찰 기록이 없다.')
    return lines


def defect_lines(data):
    lines = ['## 결함 추적', '']
    shown = [row for row in data['defects'] if row['action']]
    if not shown:
        lines.append('미해결로 기록된 결함이 없다.')
    for row in shown:
        notes = ['미해결' if row['status'] == 'open' else '수정 완료로 기록됨', f"처음 기록: {text(row['since'])}"]
        if row['reopened']:
            notes.append('수정 뒤 다시 열림')
        if row['carried']:
            notes.append(f"{text(row['updated'])} 기록 유지")
        fence = '`' * max(2, *map(len, re.findall('`{3,}', row['repro'])), 0) + '`'
        lines += [f"- **{text(row['id'])}** ({', '.join(notes)})",
                  f"  - 시험: {text(row['test'])} ({VERDICTS[row['verdict']]})", f"  - 다음 조치: {row['action']}", '',
                  *(f'  {line}' for line in (f'{fence}text', *row['repro'].splitlines(), fence)), '']
    settled = len(data['defects']) - len(shown)
    return lines + ([f'추가 조치가 없는 수정 완료 결함: {settled}건'] if settled else [])


def measurement_lines(data):
    lines = ['## 개별 측정 추세', '']
    if data['final_samples']:
        lines += ['동일한 작업량의 최종 묶음 실측(시간순): ' + ' → '.join(
            f"{text(row['run'])} {row['elapsed_ms']:,} ms" for row in data['final_samples']), '']
    if data['measurements']:
        rows = []
        for row in data['measurements']:
            latest, change = row['points'][-1], row['since_previous_ms']
            rows.append([text(row['id']), text(row['workload']), text(latest['run']),
                         f"{latest['before_ms']:,} → {latest['after_ms']:,} ({row['change_ms']:+,})",
                         f'{change:+,}' if change is not None else '비교 없음', TRENDS[row['status']]])
        lines += table(['측정', '작업 조건', '최근 채택 실행', '변경 전 → 후 ms', '이전 개선 대비 이번 기준 또는 최종 확인 ms', '상태'], rows)
        lines += ['', '각 값은 해당 작업 조건에서만 유효하며 합산하지 않는다. 전체 검증 시간의 변화가 아니다. '
                  '회귀 의심은 반복 측정으로 편차와 구별한다.']
    else:
        lines.append('같은 환경에서 채택한 측정이 없다.')
    if data['rejected_measurements']:
        lines += ['', '채택하지 않아 추세에서 제외: ' + ', '.join(map(text, data['rejected_measurements']))]
    return lines


def markdown(analysis):
    """Render the result of analyze as Korean Markdown."""
    lines = [f"# 검증 유지보수 분석: {text(analysis['run'])}", '',
             f"환경: {text(analysis['environment'])} · 시작: {text(analysis['started'])}", '',
             f"같은 환경의 이전 실행 {analysis['compared_runs']}회와 비교했다."
             + (f" 환경이 다른 {analysis['other_environment_runs']}회는 시험 결과·검증 범위·시간 비교에서 제외했다."
                if analysis['other_environment_runs'] else '')]
    for section in (defect_lines, test_lines, candidate_lines, coverage_lines, measurement_lines):
        lines += ['', *section(analysis)]
    recent = analysis['costs'][-2:]
    lines += ['', '## 유지보수 비용', '',
              *table(['실행', '전체 경과 ms', '명령 실행 ms'],
                     [[text(row['run']), f"{row['elapsed_ms']:,}", f"{row['command_ms']:,}"] for row in recent]),
              '', '전체 경과에는 분석과 대기가 포함된다. 명령 실행 시간과 더하지 않는다.']
    return '\n'.join(lines) + '\n'
