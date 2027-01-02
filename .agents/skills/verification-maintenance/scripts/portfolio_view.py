"""Format measured coverage, remaining defects and savings without deciding their status."""

from itertools import groupby
import re

from comparison import cell as text
from portfolio import ACTIONS, COVERAGE, DEFECTS, KINDS, LAYERS, MIN_SAMPLES, MODES, OPERATING, OUTCOMES, PROBLEMS


VERDICTS = OUTCOMES | {'expected_failure': '예상된 실패 (통과 아님)', 'skipped': '건너뜀 포함',
                       'error': '실행 오류 (시험 판정 아님)', 'unobserved': '이번 기록 없음'}
TRENDS = {'new': '첫 측정', 'held': '편차와 구별 불가', 'regressed': '회귀 의심', 'faster': '이전 개선보다 빠름',
          'insufficient': '반복 측정 부족', 'unchecked': '이번에 재측정하지 않음'}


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


def advice(row):
    step = row['recommendation']
    missing = f" · 미확인: {', '.join(step['missing'])}" if step['missing'] else ''
    return f"  - 권장: {ACTIONS[step['action']]} · {text(step['reason'])}{missing}"


def unranked(row):
    return row['kind'] == 'cost' and row['frequency'] is None and row['recommendation']['action'] != 'oracle'


def candidate_lines(data):
    lines = ['## 다음 후보', '']
    if data['candidates']:
        rows = [['순위 없음' if unranked(row) else str(index),
                 KINDS[row['kind']], text(row['id']),
                 text(row['reason']) + (' (보류 뒤 조건 변경)' if row['reopened'] else ''),
                 *('미확인' if row[key] is None else f'{row[key]:,}'
                   for key in ('frequency', 'daily_critical_ms', 'daily_wall_ms', 'setup_ms'))]
                for index, row in enumerate(data['candidates'], 1)]
        lines += table(['순서', '종류', 'ID', '이유', '하루 횟수', '하루 완료 지연 ms', '하루 실행 ms', '회당 준비 ms'], rows)
        lines += ['', '완료 지연과 준비 시간은 실행 시간에 포함된 값이다. 서로 더하지 않는다.', '', '### 순서와 권장 조치의 근거', '',
                  *(line for row in data['candidates'] for line in (
                      f"- **{text(row['id'])}**: {text(' · '.join(row['rationale']))}", advice(row))), '',
                  '실패·반례와 검증 누락은 확인한 결함, 고유 조건, 반복 비용 순으로 비교한다. '
                  '반복 비용 후보는 검출력이나 판정이 부실하다는 근거가 있으면 앞에 두고, 나머지는 비용부터 비교한다. '
                  '비용이 같을 때만 결함과 조건을 본다. 미확인은 0으로 보지 않고 뒤에 둔다. '
                  '시험 수는 효과의 근거로 쓰지 않는다. 1개당 비용은 후보끼리 비교하는 값이며 앞으로 결함을 찾을 확률이 아니다.']
    else:
        lines.append('새로 진행할 후보가 없다.')
    lines += ['', '## 보류한 후보', '']
    if not data['deferrals']:
        return [*lines, '없음']
    rows = []
    for row in data['deferrals']:
        note = ('이전 보류 유지' if row['carried'] else '조건이 바뀜: 보류를 유지할지 확인' if row['changed']
                else '반복 보류' if row['count'] > 1 else '이번에 보류')
        rows.append([text(row['id']), KINDS[row['kind']], text(row['reason']), text(row['fingerprint']),
                     str(row['count']), text(row['since']), note])
    return lines + table(['ID', '종류', '보류 이유', '조건 지문', '같은 조건의 보류 횟수', '처음 보류한 실행', '상태'], rows)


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
    lines = ['## 실패·실행 오류·불안정한 시험', '']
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
        notes = [DEFECTS[row['status']], f"처음 기록: {text(row['since'])}"]
        if row['reopened'] and row['status'] != 'reopened':
            notes.append('수정 뒤 다시 열림')
        if row['carried']:
            notes.append(f"{text(row['updated'])} 기록 유지")
        fence = '`' * max(2, *map(len, re.findall('`{3,}', row['repro'])), 0) + '`'
        steps = [f"{text(next(events)['run'])} {DEFECTS[status]}"
                 for status, events in groupby(row['events'], key=lambda event: event['status'])]
        lines += [f"- **{text(row['id'])}** ({', '.join(notes)})",
                  *([f"  - 상태 변화: {' → '.join(steps)}"] if len(steps) > 1 else []),
                  f"  - 시험: {text(row['test'])} ({VERDICTS[row['verdict']]})", f"  - 다음 조치: {row['action']}", '',
                  *(f'  {line}' for line in (f'{fence}text', *row['repro'].splitlines(), fence)), '']
    settled = len(data['defects']) - len(shown)
    return lines + ([f'추가 조치가 없는 수정 완료 결함: {settled}건'] if settled else [])


def spread(point, side):
    samples = point[f'{side}_samples']
    detail = f'{min(samples):,}–{max(samples):,}, {len(samples)}회' if samples else '반복 표본 없음'
    return f"{point[f'{side}_ms']:,} ({detail})"


def measurement_lines(data):
    lines = ['## 개별 측정 추세', '']
    if data['measurements']:
        rows = []
        for row in data['measurements']:
            latest, change, difference = row['points'][-1], row['change_ms'], row['since_previous_ms']
            rows.append([text(row['id']), text(row['workload']), text(latest['run']),
                         f"{spread(latest, 'before')} → {spread(latest, 'after')}",
                         f'{change:+,}' if change is not None else '단축 판정 없음',
                         f'{difference:+,}' if difference is not None else '수치 비교 없음', TRENDS[row['status']]])
        lines += table(['측정', '작업 조건', '최근 채택 실행', '변경 전 → 후 ms 중앙값 (범위, 회차)', '변화 ms',
                        '이전 개선 뒤 대비 이번 변경 전 ms', '상태'], rows)
        lines += ['', '각 값은 해당 작업 조건에서만 유효하며 합산하지 않는다. 전체 검증 시간의 변화가 아니다. '
                  f'이전 실행과의 차이는 양쪽을 {MIN_SAMPLES}회 이상 측정하고 범위가 겹치지 않을 때만 수치로 쓴다. '
                  '실행 시점의 장비 부하도 섞일 수 있으므로 회귀 의심은 다시 측정해 확인한다.']
    else:
        lines.append('같은 환경에서 채택한 측정이 없다.')
    if data['rejected_measurements']:
        lines += ['', '채택하지 않아 추세에서 제외: ' + ', '.join(map(text, data['rejected_measurements']))]
    if data['final_samples']:
        lines += ['', '## 최종 묶음 실측', '', '동일한 작업량의 결과(시간순): ' + ' → '.join(
            f"{text(row['run'])} {row['elapsed_ms']:,} ms" for row in data['final_samples']), '',
                  '실행마다 한 번 잰 묶음 전체의 시간이다. 개별 개선의 유지나 회귀를 판정하는 근거로 쓰지 않는다.']
    return lines


def days_text(days):
    return '계산 불가' if days is None else '0.1 미만' if days < 0.1 else f'{days:,.1f}'


def operating_lines(savings):
    rows = []
    for row in savings:
        if not row['operating_ms'] and row['daily_saved_ms'] is None:
            continue
        missing = ', '.join(OPERATING.get(key, '비교 명령') for key in row['operating_missing'])
        status = {'measured': '모두 측정', 'partial': f'일부 미측정: {missing}', 'missing': '운영 비용 기록 없음',
                  'resumed': '중단 후 재개하여 계산하지 않음'}[row['operating_status']]
        total = row['operating_total_ms']
        rows.append([text(row['id']), *(f"{row['operating_ms'][key]:,.0f}" if key in row['operating_ms'] else '미측정'
                                        for key in OPERATING),
                     '계산 불가' if total is None else f'{total:,.0f}', days_text(row['operating_payback_days']), status])
    if not rows:
        return []
    return ['### 후보별 운영 비용', '',
            *table(['측정', *(f'{label} ms' for label in OPERATING.values()), '비교 명령 포함 합계 ms',
                    '운영 비용 포함 회수 일수', '자료 상태'], rows), '',
            '합계와 회수 일수는 모든 항목과 비교 명령 시간을 측정한 후보에만 계산한다. 미측정 항목을 0으로 보지 않는다.', '']


def saving_lines(data):
    lines = ['## 예상 절감', '']
    if not data['savings']:
        return [*lines, '이번에 채택한 측정이 없어 추정하지 않는다.']
    estimated = [row for row in data['savings'] if row['daily_saved_ms'] is not None]
    if estimated:
        rows = []
        for row in estimated:
            investment = row['investment_ms']
            rows.append([text(row['id']), f"{row['saved_ms']:,}", f"{row['frequency']:,}", f"{row['daily_saved_ms']:,}",
                         f'{investment:,}' if investment else '미측정', days_text(row['payback_days'])])
        lines += table(['측정', '회당 단축 ms', '하루 횟수', '하루 절감 ms', '비교 명령 ms', '명령 시간 회수 일수'], rows)
        lines += ['', '회당 단축은 반복 실측의 중앙값 차이이고, 하루 절감과 회수 일수는 같은 범위를 같은 횟수로 실행한다고 본 추정이다. '
                  '명령 시간 회수 일수는 준비 실행을 포함한 비교 명령 시간만 센다. 중단 후 재개한 후보의 회수 일수는 계산하지 않는다. '
                  '검토·대기 시간, 에이전트 사용 비용과 인건비는 포함하지 않는다. 항목끼리 합산하지 않는다.', '']
    lines += operating_lines(data['savings'])
    lines += [f"- {text(row['id'])}: 추정하지 않음 ({row['reason']})" for row in data['savings'] if row['reason']]
    return lines


def markdown(analysis):
    """Render the result of analyze as Korean Markdown."""
    lines = [f"# 검증 유지보수 분석: {text(analysis['run'])}", '',
             f"환경: {text(analysis['environment'])} · 시작: {text(analysis['started'])}", '',
             f"같은 환경의 이전 실행 {analysis['compared_runs']}회와 비교했다."
             + (f" 환경이 다른 {analysis['other_environment_runs']}회는 시험 결과·검증 범위·시간 비교에서 제외했다."
                if analysis['other_environment_runs'] else '')]
    for section in (defect_lines, test_lines, candidate_lines, coverage_lines, measurement_lines, saving_lines):
        lines += ['', *section(analysis)]
    recent = analysis['costs'][-2:]
    lines += ['', '## 유지보수 비용', '',
              *table(['실행', '전체 경과 ms', '명령 실행 ms'],
                     [[text(row['run']), f"{row['elapsed_ms']:,}", f"{row['command_ms']:,}"] for row in recent]),
              '', '전체 경과에는 분석과 대기가 포함된다. 명령 실행 시간과 더하지 않는다.']
    return '\n'.join(lines) + '\n'
