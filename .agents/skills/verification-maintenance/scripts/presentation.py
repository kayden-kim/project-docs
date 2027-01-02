"""Render the comparison and the morning report from already judged records."""

from statistics import median

import policy
from comparison import EXCEPTIONS, GOALS, cell, summarize
from continuity import condition_lines, records
from portfolio_view import markdown
from verdict import accepted, current_plan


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
    if record.get('repair_kind') == 'tests':
        lines.append('- 검증 코드 수정 · 제품 결함의 수정 근거가 아님')
    for item in record.get('replays', ()):
        witness, run = item['witness'], item['run']
        lines.append(f"- 재현 {item['side']} · {item['test']} · {witness['replay']['rule']} · "
                     f"입력 {witness['input_sha']} · 종료 {run['code']} · {run['path']}")
    for test, violation in result['violations'].items():
        status = '별도 수정 필요' if test in result['outstanding'] else '수정 전'
        lines.append(f'- {status} · {test} · {cell(violation)}')
    for run in record.get('red_runs', []):
        lines.append(f"- 결함 버전 회귀 확인 · {run['suite']} · {run['tree']} · {run['path']}")
    lines.extend(recheck_lines(record))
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


def recheck_lines(owner):
    for proof in owner.get('rechecks', ()):
        yield f"- 결함 재확인 {proof['id']} · {', '.join(proof['fingerprints'])} · {proof['tree']}"
        if proof.get('adopted'):
            yield '  - 검증 의존성으로 확인한 파일: ' + ', '.join(proof['adopted'])
        for run in [*(r['run'] for r in proof['replays']), *proof['runs']]:
            yield f"  - {run['suite']} · 종료 {run['code']} · {run['path']}"


def delegation(state):
    from datetime import datetime, timezone
    import first_failure
    end = datetime.fromtimestamp(state['deadline'], timezone.utc).isoformat()
    initial = datetime.fromtimestamp(state['original_deadline'], timezone.utc).isoformat()
    yield f"위임 {state['plan']['purpose']} · 최초 마감 {initial} · 현재 마감 {end} · 누적 명령 {state['sequence']}회"
    if 'extension' in state:
        yield '연장 근거: ' + state['extension']['reason']
    yield from first_failure.lines(state)


def morning(state):
    lines = ['# 검증 유지보수: ' + state['plan'].get('scope_name', state['plan']['scope']), '',
             '**완료**' if state['complete'] else '**미완료 · 채택 보류**', '', state['status'], '',
             f"기준 버전: {state['revision']} · 시작 {state['started']} · 마지막 기록 {state['updated']}", '',
             markdown(state['analysis']), '', '## 변경 판정', '']
    cost = state['summary']['cost']
    lines.append('시작 시 관찰 조건 비교 기준: ' + (state['summary']['condition_base'] or '미측정'))
    lines += condition_lines(state['summary']['condition_changes'])
    lines.extend(policy.lines(state))
    lines.extend(delegation(state))
    lines.append(f"보존한 결함 버전 {len(state.get('regression_guards', {}))}개 · 이전 저널 기록 "
                 f"{cost.get('journal_writes', 0)}회 {cost.get('journal_bytes', 0):,}바이트 · "
                 f"보고서 지문 대조 {cost.get('report_checks', 0)}회")
    lines += [f"입력 파일 {cost.get('hashed_files', 0):,}회 · {cost.get('hashed_bytes', 0):,}바이트 · "
              f"Git {cost.get('git_calls', 0)}회 {cost.get('git_ms', 0):.1f} ms · "
              f"내용 지문 {cost.get('hash_ms', 0):.1f} ms (입력 대조에 포함)"]
    lines += [f"입력 대조 {cost['snapshots']}회 {cost['snapshot_ms']:.1f} ms · "
              f"원본 재검사 {cost['verify_ms']:.1f} ms · 결과 수집 {cost['parse_ms']:.1f} ms · "
              f"명령 준비 {cost['spawn_ms']:.1f} ms(명령 시간에 포함)", '']
    lines += [f"이력 조회 {cost['history_ms']:.1f} ms · 이전 보고서·저널 기록 {cost['write_ms']:.1f} ms", '',
              '명령 시간 내역(전체 경과에 포함, 사본 준비·수동 대기는 별도 미측정):']
    labels = {'probe': '관찰', 'baseline': '선택 밖 최초 기준', 'keep': '채택 후보', 'open': '진행 중',
              'defer': '보류', 'revert': '기각', 'final': '최종 묶음', 'required': '필수 단계',
              'red': '결함 버전 회귀 확인', 'replay-red': '변경된 검증 코드로 결함 재현',
              'replay-before': '기존 반례', 'replay-after': '수정 후 반례',
              'replay-final': '최종 반례'}
    for bucket, elapsed in cost['commands'].items():
        lines.append(f"- {labels[bucket]}: {elapsed:,} ms")
    lines.append('')
    if timings := state['summary']['timings']:
        lines += ['### 원본에서 오래 걸린 시험', '', '측정값 상위 10건. 병렬·상하위 시간은 합산하지 않는다.', '',
                  '| 시험 | 단계 | 시간 ms | 시도 | 재시도 ms | 원본 |', '|---|---|---:|---:|---:|---|']
        for item in timings:
            lines.append('| ' + ' | '.join(cell(item.get(key, '미측정')) for key in
                                           ('test', 'side', 'duration_ms', 'attempts', 'retry_ms', 'source')) + ' |')
        lines.append('')
    for test, rule in state['plan'].get('exceptions', {}).items():
        lines.append(f"- 사전 제외(통과 아님): {test} · {rule['status']} · {rule['reason']}")
    for run in records(state):
        temp = run.get('temp')
        if temp and temp['cleanup'] == 'retained':
            lines.append(f"- 정리 보류: {temp['run']}/{temp['path']} · {temp['reason']}")
    for key, obligation in current_plan(state)['coverage'].items():
        if not obligation['tests']:
            lines.append(f"- 관찰 누락: {key} · {obligation['observe']}")
    if state['finals'] and 'review' in state['finals'][-1]:
        lines.append('- 변경 없는 검토 제출: ' + ', '.join(state['finals'][-1]['review']) +
                     ' (제출한 단언 대조 근거이며 자동으로 동등성을 증명하지 않음)')
    for key, proof in state['summary']['attestations'].items():
        lines.append(f"- 직접 확인: {key} · 근거 {proof['run']}/{proof['change']} · {proof['evidence']}")
    for row in state['changes']:
        key = row['change']['id']
        decision = ('최종 채택 · 적용 상태와 실행 원본 확인' if state['complete'] and row['decision'] == 'keep'
                    else f"{row['decision']} · {row['reason']}")
        lines.append(f"- [{key}]({key}/comparison.md) · {decision}")
    if state['finals']:
        final = state['finals'][-1]
        lines += ['', '## 최초 기준과 최종 묶음', '', f"최종 입력 지문: {final['tree']}"]
        lines.extend(recheck_lines(final))
        baseline = next((r for r in accepted(state) if r['base'] == state['initial']
                         and len(r['suites']) == len(state['plan']['suites'])), None)
        suite = [r for r in final['runs'] if r['side'] == 'final']
        if baseline:
            result = baseline['result']
            lines += ['', '변경 전 경과 ms: ' + durations(result['times']['before']),
                      f"변경 전 수집: {len(result['before'])}개"]
        if suite:
            measured = summarize(suite)
            lines.append(f"최종 경과 ms: {measured['ms']} · 수집 {len(measured['cases'])}개 (최종 확인, 단축 판정 아님)")
        for item in final['replays']:
            run = item['run']
            lines.append(f"- 반례 재현 {item['test']} · 입력 {item['witness']['input_sha']} · "
                         f"종료 {run['code']} · {run['path']}")
        for gate, suite_name in final.get('shared', {}).items():
            lines.append(f'- 필수 단계 {gate}: 최종 묶음 {suite_name}의 동일 실행 원본으로 판정')
        for run in final['runs']:
            kind = run.get('kind', 'suite')
            source = '설계 결과 재사용' if run['reused'] else '명령 종료 기준' if kind == 'command' else '직접 실행'
            lines.append(f"- {run['suite']} ({kind}): 종료 {run['code']} · "
                         f"{run.get('error') or run['interruption'] or source} · {run['path']}")
    return '\n'.join(lines) + '\n'
