"""Compare measured suites, not descriptions of what a command should have run."""

from statistics import median


LAYERS = ('unit', 'integration', 'e2e', 'property', 'formal')
GOALS = {'speed': '시간 단축', 'simplify': '시험 간소화', 'repair': '결함 수정', 'coverage': '조건 보강'}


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


def problem(plan, batch):
    if [r['suite'] for r in batch] != list(plan['suites']):
        return '실행 묶음 누락'
    for run in batch:
        if run['interruption'] or run.get('error') or run['code'] != 0 or run['reused']:
            return f"{run['suite']}: {run.get('error') or run['interruption'] or '명령 실패 또는 결과 재사용'}"
        if not run['cases'] or set(run['cases'].values()) != {'passed'}:
            return f"{run['suite']}: 실패·건너뜀·불안정 또는 수집 누락"
    return None


def coverage_delta(plan, change, left, right, issues):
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
    for batch in runs:
        side = batch[0]['side']
        item = summarize(batch)
        if not batch[0]['warmup']:
            measured.append(side)
            sides[side].append(item['ms'])
        fault = problem(plan, batch)
        if fault and not (goal == 'repair' and side == 'before' and all(
                not r.get('error') and not r['interruption'] and not r['reused'] and r['code'] in (0, 1)
                and r['cases'] and set(r['cases'].values()) <= {'passed', 'failed'} for r in batch)):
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
    if goal == 'speed' and any(not {'cases', 'proofs', 'states'} & work.keys() for work in volume.values()):
        issues.append('형식·속성 검사의 실제 탐색·판정량 미확인')
    if goal != 'speed':
        for test, work in volume.items():
            replacement = change.get('reductions', {}).get(test, {}).get('to', test)
            after_work = next_volume.get(replacement, {})
            if work != after_work and (test not in change.get('reductions', {}) or
                                      test in plan.get('protected', [])):
                issues.append(f'{test}: 설명되지 않은 검사 작업량 변경')
    if goal == 'repair' and ('failed' not in left.values() or not any(
            left.get(t) == 'failed' and right.get(t) == 'passed'
            for row in plan['coverage'].values() for t in row['tests'])):
        issues.append('같은 검사에서 수정 전 실패와 수정 후 통과를 확인할 수 없음')
    if goal == 'coverage' and not any(set(v) - set(plan['coverage'][k]['tests']) for k, v in change.get('add', {}).items()):
        issues.append('추가 검사의 근거 없음')
    coverage = coverage_delta(plan, change, left, right, issues) if left and right else {}
    result = timing(sides['before'], sides['after'], goal) if not issues else '비교 불가'
    if goal == 'speed' and result != '단축':
        issues.append('속도 개선 미확인: ' + result)
    return dict(times=sides, before=left, after=right, coverage=coverage,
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


def render(record):
    change, result = record['change'], record['result']
    state = {'open': '보류', 'defer': '보류', 'revert': '기각', 'keep': '채택 후보'}[record['decision']]
    lines = [f"# 검증 비교: {record['scope']} / {change['id']}", '',
             f"**{state}** · {GOALS[change['goal']]} · {result['timing']}", '', change['change'], '',
             f"대상 파일: {', '.join(change['files'])}", '', f"판단 근거: {record['reason']}", '',
             f"기준 커밋: {record['revision']} · 환경: {record['conditions']}", '',
             '실행 원본과 회차별 명령·종료 코드·지문: [comparison.json](comparison.json)', '']
    lines.extend(f'- {issue}' for issue in result['issues'])
    a, b = result['times']['before'], result['times']['after']
    lines += ['', '| 항목 | 변경 전 | 변경 후 |', '|---|---|---|',
              f"| 입력 지문 | {record['base']} | {record.get('target') or '미확인'} |",
              f'| 경과 ms 중앙값 (범위, 회차) | {durations(a)} | {durations(b)} |']
    for label, status in [('통과', 'passed'), ('실패', 'failed'), ('건너뜀', 'skipped'), ('불안정', 'flaky')]:
        counts = [list(result[k].values()).count(status) if result[k] else '미확인' for k in ('before', 'after')]
        lines.append(f'| {label} | {counts[0]} | {counts[1]} |')
    if a and b and result['timing'] != '비교 불가':
        delta = median(b) - median(a)
        lines += ['', f'대상 묶음 시간 변화: {delta:+g} ms ({100 * delta / median(a):+.1f}%)']
    lines += ['', '| 조건·관찰값 | 변경 전 | 변경 후 | 직접 대조 근거 |', '|---|---|---|---|']
    for key, row in record['coverage'].items():
        after = result['coverage'].get(key, {})
        evidence = record.get('review', {}).get(key, {}).get('evidence', '미확인')
        cells = [f"{key} · {row['observe']}", ', '.join(row['tests']), ', '.join(after.get('tests', [])), evidence]
        lines.append('| ' + ' | '.join(cell(x or '미확인') for x in cells) + ' |')
    for old, replacement in change.get('reductions', {}).items():
        lines += ['', f"- {old} → {replacement['to']}: {replacement['reason']}"]
    return '\n'.join(lines) + '\n'
