"""Render the result of operations.inspect_runs as Korean Markdown. Every judgement is made there, none here."""

from comparison import cell
from effects import DECISIONS as DECIDED, LONG_TERM, UNATTRIBUTED
from operations import PARTS
from portfolio_view import table


STATUS = {'complete': '완료', 'incomplete': '미완료 종료', 'active': '진행 중', 'unsealed': '종료 이력 없음',
          'abandoned': '손상·중단으로 종료', 'unknown': '종료 기록 확인 불가'}
EVIDENCE = {'verified': '일치', 'missing': '없음', 'corrupt': '손상', 'unsupported': '다른 버전',
            'unverified': '대조 불가', 'active': '진행 중'}
REASONS = {'active': '진행 중', 'unsealed': '종료 이력에 없음', 'damaged': '손상 원인 미확인', 'defect': '미해결 결함',
           'failure': '해소되지 않은 실패', 'deferral': '보류 중인 후보', 'attestation': '이어 쓰는 직접 확인 근거',
           'guard': '이어 쓰는 반례 회귀 기준', 'reference': '환경별 마지막 완료 기준'}
DECISIONS = {'deployed': '최종 반영', 'unconfirmed': '채택 후보였으나 최종 미확인', 'rejected': '기각', 'deferred': '보류'}
INDEX = {'missing': '없음', 'unusable': '읽을 수 없음', 'stale': '종료 요약과 다름', 'outdated': '이전 형식: 다음 실행에서 갱신',
         'current': '종료 요약 목록과 같음'}
RECOVERY = {'missing': '색인이 없어', 'unusable': '색인을 읽을 수 없어', 'outdated': '색인이 이전 형식이라',
            'late': '색인에 집계한 실행보다 오래된 종료 요약이 새로 있어'}
PURPOSES = {'operation': '실제 정기 운영', 'exercise': '연습·성능 비교', 'unknown': '목적 미기록'}
INCIDENTS = {'detected': '검출', 'missed': '놓침', 'regressions': '축소 뒤 회귀'}
# Weeks shown in Markdown. The JSON output holds all of them.
WEEKS = 12
GOALS = {'repair': '수정', 'coverage': '보강', 'optimization': '최적화'}
READS = {'index': '색인', **PARTS}
SAMPLED = {'elapsed_ms': '전체 경과', 'command_ms': '명령 시간', 'decisions': '변경 판정', 'incidents': '사건',
           'commands': '명령 결과', 'interruptions': '중단', 'resumes': '재개'}


def _volume(value, absent='없음'):
    if value is None:
        return absent
    return f'{value:,} B' if value < 1024 else f'{value / 1024:,.1f} KiB' if value < 1 << 20 else f'{value / (1 << 20):,.1f} MiB'


def _number(value, unit=''):
    return '미확인' if value is None else f'{value:,}{unit}'


def _rate(value):
    return '미확인' if value is None else f'{value:.1%}'


def _listed(items, limit=3):
    return ', '.join(map(cell, items[:limit])) + (f' 외 {len(items) - limit}개' if len(items) > limit else '')


def _selection_lines(data):
    chosen, latest = data['selection'], data['selection']['latest']
    lines = [f"조회 시점 {data['as_of']} · 종료한 실행 {chosen['closed']}회 중 {chosen['included']}회 집계 · 마지막 종료 "
             + (f"{cell(latest['run'])} ({latest['closed']})" if latest else '미확인'), '']
    if data['scope_sources']:
        lines += [f"이어받은 이전 범위: {_listed(data['scope_sources'])}. 그 범위의 실행은 이 집계에 포함하지 않는다.", '']
    if chosen['mode'] == 'quick':
        lines.append('**빠른 조회**: 색인과 아직 색인에 없는 종료 요약만 읽었다. 실행 원본은 대조하지 않았다.')
    elif chosen['mode'] == 'limit':
        lines.append(f"**최근 {chosen['limit']}회 조회**: 표에 있는 실행만 원본과 대조했다. 나머지 {len(chosen['omitted'])}회의 "
                     '원본 상태는 미확인이다.')
    else:
        lines.append('**전체 조회**: 이 범위의 모든 실행을 남아 있는 원본과 대조했다.')
    if chosen['recovery']:
        lines.append(f"{RECOVERY[chosen['recovery']]} 이번에는 종료 요약을 모두 읽었다.")
    reads = data['reads']
    return [*lines, '', f"읽은 자료: 파일 {reads['files']:,}개 · {_volume(reads['bytes'])} · 조회 {reads['elapsed_ms']:,.1f} ms ("
            + ' · '.join(f"{READS[kind]} {row['files']:,}개 {_volume(row['bytes'])} {row['ms']:,.1f} ms"
                         for kind, row in reads['kinds'].items() if row['files']) + ')']


def _sample_lines(samples):
    """Show each cohort on its own. Adding an exercise to regular runs would make neither number meaningful."""
    lines = ['## 기간별 실행 기록', '', '조회 범위와 관계없이 종료한 모든 실행을 센다. 횟수와 시간만 나타내며 효과를 추정하지 않는다.', '']
    rows, notes = [], []
    for purpose, label in PURPOSES.items():
        row = samples[purpose]
        if not row['closed'] and not row['unclosed']:
            continue
        unclosed, commands, gap = row['unclosed'], row['commands'], row['longest_gap']
        rows.append([label, str(row['closed'] + len(unclosed or ())), f"{row['complete']} / {row['incomplete']}",
                     _number(None if unclosed is None else len(unclosed)),
                     f"{row['first'] or '미확인'} ~ {row['last'] or '미확인'}", f"{row['days']}일",
                     f"{_number(row['elapsed_ms'], ' ms')} / {_number(row['command_ms'], ' ms')}"])
        notes.append(f"- {label}: 마지막 완료 뒤 미완료 {row['unfinished_streak']}회 · 가장 긴 미기록 간격 "
                     + (f"{gap['days']:g}일 ({cell(gap['after'])} ~ {cell(gap['before'])})" if gap else '미확인')
                     + f" · 중단 {_number(row['interruptions'], '번')} · 재개 {_number(row['resumes'], '번')}")
        if commands:
            notes.append(f"  - 명령 {commands['total']}개: 0이 아닌 종료 {commands['nonzero']}개(수정 전 재현 포함) · "
                         f"중단 {commands['interrupted']}개 · 결과 사용 불가 {commands['unusable']}개")
        if row['incidents']:
            names = {'detected': '검출', 'missed': '미검출', 'reduction_regression': '축소 뒤 회귀'}
            notes.append('  - 보고한 사건: ' + ' · '.join(f'{names[key]} {count}건' for key, count in row['incidents'].items()))
        if unclosed:
            notes.append('  - 종료 이력이 없는 실행: ' + _listed([f"{item['id']} ({STATUS[item['status']]})" for item in unclosed]))
        if row['unrecorded']:
            notes.append('  - 기록이 없어 합계에서 빠진 실행: '
                         + ' · '.join(f'{SAMPLED[key]} {count}회' for key, count in row['unrecorded'].items()))
    if not rows:
        return [*lines, '종료한 실행이 없다.']
    return [*lines, *table(['목적', '시도', '완료 / 미완료', '종료하지 않음', '첫 시작 ~ 마지막 시작', '실행일(UTC)',
                            '전체 경과 / 그중 명령'], rows),
            '', *notes, '', '예약 일정은 알 수 없으므로 미기록 간격을 누락된 실행으로 단정하지 않는다.']


def _times(maintenance):
    others = [f'{label} {_number(maintenance[key])}' for key, label in (('exercise', '연습'), ('unknown', '목적 미기록'))
              if maintenance[key] != 0]
    return _number(maintenance['total'], ' ms') + (f" ({', '.join(others)} 포함)" if others else '')


def _saved(rows):
    return '<br>'.join(f"{cell(row['evidence'])}: {row['saved_ms']:,} ms → 누적 {_number(row['net_ms'], ' ms')}"
                       for row in rows) or '미확인'


def _week_cells(week, suite):
    """One row of the table. An unknown value is never shown as zero."""
    runs, decisions = week['runs'], week['decisions']
    incidents = [f'{label} {len(week[key])}' for key, label in INCIDENTS.items() if week[key]]
    times = None if week['suites'] is None else [
        row for row in week['suites'] if suite and all(row[key] == suite[key] for key in suite)]
    return [week['start'][:10] + {'first': ' (첫 주)', 'current': ' (진행 중)', None: ''}[week['partial']],
            f"{runs['complete']} / {runs['incomplete']}",
            _times(week['maintenance_ms']) + (' (하한)' if week['unpriced'] else ''),
            ' / '.join(str(decisions[key]) for key in DECIDED),
            f"{_number(week['repeated'])} / {_number(None if week['on_hold'] is None else len(week['on_hold']))} / "
            f"{week['recovered']}",
            ' · '.join(incidents) or '미확인', f"{len(week['defects']['registered'])} / {len(week['defects']['fixed'])}",
            _number(week['reduced_tests']), f"{times[0]['median_ms']:,} ms ({len(times[0]['samples_ms'])}회)" if times else '미확인',
            _saved(week['savings']), _volume(week['added_bytes'], '미확인')]


def _window_line(label, found):
    counts = [f'{name} {_number(found[key], "건")}' for key, name in INCIDENTS.items()]
    return (f"- {label} ({found['start'][:10]} ~ {found['end'][:10]}, 운영 기록이 있는 주 {found['observed']}/{LONG_TERM}): "
            f"유지보수 {_number(found['maintenance_ms'], ' ms')}{' (하한)' if found['unpriced'] else ''} · "
            f"최종 반영 {_number(found['decisions']['deployed'], '건')} · {' · '.join(counts)} · "
            f"축소 검사 {_number(found['reduced_tests'], '개')} · 저장 증가 {_volume(found['added_bytes'], '미확인')} · "
            f"마지막 누적 순절감 {_number(found['net_ms'], ' ms')}")


def _weekly_lines(found):
    lines = ['## 주별 운영 추적', '', '월요일 00:00(UTC)에 시작하는 주다. 판정·사건·결함·축소·절감은 실제 운영만, 유지보수 경과와 저장량은 '
             '모든 목적을 포함한다.', '']
    weeks = [week for week in found['weeks'] if any(week['runs'].values()) or week['unpriced'] or week['savings']]
    if weeks:
        lines += table(['주', '완료 / 미완료', '유지보수 경과', '반영 / 미확인 / 기각 / 보류', '반복 시도 / 보류 후보 / 재개 후 완료', '보고한 사건',
                        '결함 등록 / 수정 확인', '줄인 검사', '최종 전체 검사 중앙값', '외부 실측 절감 → 누적 순절감', '저장 증가'],
                       [_week_cells(week, found['suite']) for week in weeks[-WEEKS:]]) + ['']
        if len(weeks) > WEEKS:
            lines.append(f'- 기록이 있는 이전 {len(weeks) - WEEKS}주는 `--json`의 `weekly.weeks`에서 확인한다.')
        if idle := len(found['weeks']) - len(weeks):
            lines.append(f'- 실행도 실측도 없는 주 {idle}주는 표에서 뺐다. 누락된 실행으로 단정하지 않는다.')
        for label, key in ((f'최근 {LONG_TERM}주', 'recent'), (f'그 전 {LONG_TERM}주', 'previous')):
            if found[key]:
                lines.append(_window_line(label, found[key]))
    for row in found['limits']:
        lines.append(f"- 한계: {row['reason']}" + (f" ({_listed(row['items'])})" if row['items'] else ''))
    return lines


def _growth_lines(found):
    if found is None:
        return ['- 저장량 증가: 미확인 (이번 조회에서 보고서 용량을 재지 않음)']
    if not found['start']:
        return ['- 저장량 증가: 미확인 (시작 시각을 확인한 실행 없음)']
    lines = [f"- 첫 실행 뒤 늘어난 저장량: {_volume(found['added_bytes'], '미확인')} · "
             f"하루 평균 {_volume(found['daily_bytes'], '미확인')} ({found['start']} ~ {found['end']}, 공통 색인 제외)"]
    if found['unmeasured']:
        lines.append(f"- 원본이 없거나 바뀌어 증가량을 계산할 수 없는 실행: {_listed(found['unmeasured'])}")
    if found['empty_months']:
        lines.append(f"- 실행 기록이 없는 달: {_listed(found['empty_months'], 6)}. 저장량 0으로 보지 않는다.")
    return lines


def _storage_lines(data):
    totals, runs = data['totals'], data['runs']
    lines = ['## 저장 공간과 근거 상태', '',
             f"합계 {_volume(totals['total'], '미확인')} · "
             + ' · '.join(f"{label} {_volume(totals[part], '미확인')}" for part, label in PARTS.items())
             + f" · 색인 {_volume(data['index']['bytes'])} ({INDEX[data['index']['status']]})", '']
    if runs:
        lines += ['시작 월별 보관량(UTC, 공통 색인 제외): ' +
                  ' · '.join(f'{month} {_volume(size)}' for month, size in data['monthly'].items()), '']
        rows = []
        for row in runs:
            reasons = [REASONS[reason] + (f' ({_listed(items)})' if items else '') for reason, items in row['preserve'].items()]
            allowed = {True: '가능', False: '제외', None: '판단 불가'}[row['compressible']]
            rows.append([cell(row['id']), STATUS[row['status']], *(_volume(row['bytes'][part]) for part in PARTS),
                         ' · '.join(f"{label} {EVIDENCE[row['evidence'][part]]}" for part, label in PARTS.items()),
                         ' · '.join(reasons) or '없음', allowed])
        lines += table(['실행', '상태', *PARTS.values(), '근거 대조', '보존 이유', '오프라인 압축'], rows) + ['']
        if data['selection']['mode'] == 'full':
            ready = [row for row in runs if row['compressible']]
            size = sum(row['bytes']['journal'] + row['bytes']['report'] for row in ready)
            lines.append(f'오프라인 압축 후보: {len(ready)}개, 저널과 보고서 {_volume(size)} (압축 전 크기). '
                         '종료 요약·저널·보고서가 모두 일치하고 다른 기록이 기대지 않는 실행만 포함한다.')
        lines += [f"- {cell(row['id'])}: {_listed(row['issues'], 5)}" for row in runs if row['issues']]
    elif runs is not None:
        lines.append('이 범위의 실행 기록이 없다.')
    lines += _growth_lines(data['growth'])
    if data['unidentified']:
        lines += ['', '### 범위를 확인할 수 없는 기록 (합계에서 제외)', '',
                  *(f"- {cell(row['id'])}: {_volume(row['bytes']['total'], '용량 미확인')} · {cell(row['reason'])}"
                    + (' · 현재 진행 중으로 표시됨' if row['active'] else '') for row in data['unidentified'])]
    return lines


def _incident_lines(label, rows):
    if rows is None:
        return [f'- {label}: 미확인 (명시한 근거 없음)']
    return [f'- {label}: {len(rows)}건', *(f"  - {cell(row['id'])} · {cell(row['run'])} · {cell(row['evidence'])}" for row in rows)]


def _progress_lines(found):
    lines = ['### 판정과 진행', '']
    decisions, runs, recovery = found['decisions'], found['runs'], found['recovery']
    if decisions is None:
        lines.append('- 변경 판정: 미확인')
    else:
        lines.append(f"- 변경 판정 {decisions['total']}건: " + ' · '.join(
            f"{label} {decisions['counts'][key]}건" + ('' if decisions['rates'][key] is None else f" ({decisions['rates'][key]:.0%})")
            for key, label in DECISIONS.items()))
    stopped, abandoned = recovery['closed_without_resume'], recovery['abandoned']
    lines += [f"- 완료 {runs['complete']}회 · 미완료 종료 {runs['incomplete']}회",
              f"- 중단이 있었던 실행 {_number(runs['interrupted'], '회')} (중단 {_number(runs['interruptions'], '번')}) · "
              f"재개한 실행 {_number(runs['resumed'], '회')} (재개 {_number(runs['resumes'], '번')})",
              f"- 재개한 뒤 완료: {_number(recovery['completed'], '회')} · 재개한 실행의 완료율 {_rate(recovery['rate'])}",
              '- 중단 뒤 재개하지 않고 종료: ' + ('미확인' if stopped is None else f'{len(stopped)}회'
                                         + (f' ({_listed(stopped)})' if stopped else '')),
              '- 손상·중단으로 종료해 완료율에서 빠진 실행: ' + ('미확인' if abandoned is None else f'{len(abandoned)}회'
                                                   + (f' ({_listed(abandoned)})' if abandoned else '')),
              f"- 예비 시간까지 진입해 미완료로 종료: {_number(runs['out_of_time'], '회')} · "
              f"마감 초과: {_number(found['overdue'], '회')}",
              f"- 같은 후보 ID의 두 번째 이후 시도 비율: {_rate(found['repeat_rate'])}"]
    if found['repeated']:
        lines += ['', '반복해서 다룬 후보:', '',
                  *table(['후보', '실행', '서로 다른 조건', '보류한 실행', '시도'],
                         [[cell(row['id']), _listed(row['runs']), str(row['conditions']), str(row['deferred']),
                           _number(row['attempts'])] for row in found['repeated']])]
    else:
        lines.append('- 반복해서 다룬 후보: ' + ('미확인 (색인에 모든 시도가 남지 않음)' if found['repeated'] is None else '기록 없음'))
    return lines


def _quality_lines(found):
    defects, reductions = found['defects'], found['reductions']
    lines = ['### 결함과 축소', '',
             f"- 실제 운영에서 등록한 결함 {defects['registered']}건 · 미해결 {len(defects['unresolved'])}건"
             + (f" ({_listed(defects['unresolved'])})" if defects['unresolved'] else ''),
             *_incident_lines('실제로 검출한 결함', defects['detected']), *_incident_lines('놓친 결함', defects['missed']),
             f"- 보고한 사건 중 검출 비율: {_rate(defects['detection_rate'])}"
             + (' (검출과 미검출이 모두 보고되어야 계산)' if defects['detection_rate'] is None
                else ' (축소 뒤 회귀 제외, 보고하지 않은 결함은 포함되지 않음)'),
             f"- 최종 반영한 축소: 검사 {_number(reductions['tests'], '개')}",
             *_incident_lines('축소 뒤 보고한 회귀', reductions['regressions'])]
    if reductions['regressions']:
        for row in reductions['regressions']:
            lines.append(f"  - {cell(row['id'])} 보고 전에 축소를 반영한 실행: "
                         f"{_listed(row['earlier_reductions']) or '집계한 실행에 없음'}"
                         + (f" · 목적을 기록하지 않아 반영 여부를 모르는 축소: {_listed(row['unclassified_reductions'])}"
                            if row['unclassified_reductions'] else ''))
        lines.append('  - 시간 순서만 나타낸다. 축소가 원인이라는 뜻은 아니다.')
    return lines


def _other_lines(others):
    """What exercises and runs without a purpose recorded. Their open defects still need an owner."""
    lines = []
    for purpose, found in others.items():
        if not found:
            continue
        counts = (found['decisions'] or {}).get('counts')
        incidents = {'검출': found['defects']['detected'], '놓침': found['defects']['missed'],
                     '축소 뒤 회귀': found['reductions']['regressions']}
        reported = [f"{label} {_listed([row['id'] for row in rows])}" for label, rows in incidents.items() if rows]
        unresolved = found['defects']['unresolved']
        lines.append(f"- {PURPOSES[purpose]} {found['sealed']}회: 완료 {found['runs']['complete']}회 · 채택한 변경 "
                     + _number(counts and counts['deployed'], '건') + f" · 줄인 검사 {_number(found['reductions']['tests'], '개')}"
                     + f" · 보고한 사건 {' / '.join(reported) or '없음'} · 미해결 결함 {len(unresolved)}건"
                     + (f' ({_listed(unresolved)})' if unresolved else ''))
    return ['', '### 성과에서 뺀 기록', '', *lines] if lines else []


def _net_lines(net):
    if net['net_ms'] is None:
        lines = ['- 순절감 시간: 미확인']
        for row in net['gaps']:
            lines.append(f"  - {row['reason']}" + (f": {_listed(row['items'])}" if row['items'] else ''))
    else:
        lines = [f"- 순절감 시간 {_number(net['net_ms'], ' ms')} = 실측 절감 {_number(net['saved_ms'], ' ms')} − "
                 f"유지보수 전체 경과 {_number(net['elapsed_ms'], ' ms')} ({len(net['runs'])}회, 기각·보류·미완료 포함)",
                 f"  - 절감 측정 기간 {net['start']} ~ {net['end']}. 기간이 끝나기 전에 시작한 모든 유지보수 실행의 경과를 뺐다."]
    if net['deployed']:
        lines.append(f"  - 처음 최종 반영을 확인한 시각: {net['deployed']}. 그 전의 절감은 포함하지 않는다.")
    if net['later']:
        lines.append(f"  - 측정 기간 뒤의 실행은 비교에서 제외: {_listed(net['later'])}")
    if net['exercises']:
        lines.append(f"  - 연습 실행의 경과는 비용에 포함하고 절감·반영은 제외: {_listed(net['exercises'])}")
    if net['unclassified']:
        lines.append(f"  - 목적을 기록하지 않은 실행의 경과도 비용에 포함하고 절감·반영은 제외: {_listed(net['unclassified'])}")
    own = net['optimization']
    if own['net_ms'] is None:
        lines.append('- 최적화 작업만의 수지: 미확인')
        # The gaps of the whole balance are listed above.
        lines += [f"  - {row['reason']}" + (f": {_listed(row['items'])}" if row['items'] else '')
                  for row in own['gaps'] if row not in net['gaps']]
    else:
        lines.append(f"- 최적화 작업만의 수지 {_number(own['net_ms'], ' ms')} (최적화에 쓴 경과 {_number(own['cost_ms'], ' ms')}만 뺌, "
                     f"수정·보강 경과와 공통 경과 {_number(own['shared_ms'], ' ms')}는 제외). 전체 순절감을 대신하지 않는다.")
    return lines


def _goal_lines(spending):
    shared, unknown = spending['shared'], spending['unclassified']
    lines = ['', '목적별 경과(겹치지 않음):', '', *table(['목적', '변경', '경과', '그중 명령', '기각·보류한 변경의 경과'], [
        *([label, str(spending[goal]['changes']), *(_number(spending[goal][key], ' ms')
                                                    for key in ('wall_ms', 'command_ms', 'rejected_wall_ms'))]
          for goal, label in GOALS.items()),
        ['공통·미배정', '-', _number(shared['wall_ms'], ' ms'), _number(shared['command_ms'], ' ms'), '-']])]
    if unknown['runs']:
        lines += ['', f"목적별 기록이 없어 표에서 뺀 실행 {len(unknown['runs'])}회: 경과 {_number(unknown['elapsed_ms'], ' ms')} · "
                  f"명령 {_number(unknown['command_ms'], ' ms')} ({_listed(unknown['runs'])})"]
    return [*lines, '']


def _agent_lines(cost):
    if not cost['runs']:
        return ['- 에이전트 사용 비용: 미확인']
    if cost['conflicts']:
        return ['- 에이전트 사용 비용: 같은 근거에 서로 다른 금액이 있어 합산 보류: ' + _listed(cost['conflicts'])]
    amounts = ' · '.join(f'{currency} {micros / 1_000_000:,.4f}' for currency, micros in sorted(cost['recorded_micros'].items()))
    lines = [f"- 에이전트 사용 비용{'' if cost['complete'] else ' (기록된 금액만, 하한)'}: {amounts}. 시간 절감과 합산하지 않는다."]
    if cost['missing']:
        lines.append(f"  - 비용 기록이 없는 실행 {len(cost['missing'])}회: {_listed(cost['missing'])}")
    return lines


def _cost_lines(found):
    cost = found['cost']
    lines = ['### 비용과 절감', '',
             f"- 유지보수 전체 경과 {_number(cost and cost['elapsed_ms'], ' ms')} · "
             f"그중 명령 {_number(cost and cost['command_ms'], ' ms')} · "
             f"기각·보류한 실험의 명령 {_number(cost and cost['rejected_ms'], ' ms')}",
             *(_goal_lines(cost['by_goal']) if cost else ()),
             f"- 실제 운영의 변경에 귀속한 누적 실측 절감 {_number(found['realized_ms'], ' ms')} (동일한 근거는 한 번만 포함)"]
    for row in found['unattributed']:
        lines.append(f"  - 제외: {cell(row['evidence'])} {row['saved_ms']:,} ms · {UNATTRIBUTED[row['reason']]}"
                     + (f" · 적은 변경 {_listed(row['changes'])}" if row['changes'] else '')
                     + (f" · 가능한 변경 {_listed(row['candidates'])}" if row['candidates'] else ''))
    if found['realized_conflicts']:
        lines.append('- 같은 근거에 서로 다른 절감량이나 기간이 있어 합산 보류: ' + _listed(found['realized_conflicts']))
    if found['realized_overlaps']:
        lines.append('- 다른 실측과 기간이 겹쳐 합산 보류: ' + _listed(found['realized_overlaps']))
    lines += [*_net_lines(found['net']), *_agent_lines(found['agent_cost'])]
    if found['savings']:
        rows = []
        for row in found['savings']:
            realized = row['realized']
            estimates = [f"{cell(item['id'])} {_number(item['daily_saved_ms'], ' ms')}" for item in row['estimated']]
            proof = '없음'
            if realized:
                proof = cell(realized['evidence']) + (f" ({realized['start']} ~ {realized['end']})" if 'start' in realized else '')
            rows.append([cell(row['run']) + {'operation': '', 'exercise': ' (연습)', 'unknown': ' (목적 미기록)'}[row['purpose']],
                         ' · '.join(estimates) or '미확인',
                         _number(realized and realized['saved_ms'], ' ms'), proof])
        lines += ['', *table(['실행', '하루 절감 추정', '별도로 실측한 절감', '실측 근거'], rows), '',
                  '추정은 같은 횟수로 실행한다고 본 하루 값이고, 실측은 근거에 적힌 기간과 범위의 값이다. '
                  '누적 실측에는 서로 겹치지 않는 기간의 근거만 제출한다. 추정은 합산하지 않으며 미확인은 0이 아니다.']
    else:
        lines.append('- 절감: 추정과 실측 모두 미확인')
    return lines


def _indicator_lines(found):
    regular = found['runs']['complete'] + found['runs']['incomplete']
    lines = ['## 운영 지표', '', f"종료한 실행 {found['sealed']}회 중 실제 운영 {regular}회의 성과다. 비용은 모든 목적을 포함하며 "
             '진행 중인 실행은 제외한다.']
    if found['unrecorded']:
        lines.append(f"{len(found['unrecorded'])}회는 운영 기록이 없어 판정·중단·재개·사건 집계에서 빠졌다: {_listed(found['unrecorded'])}")
    return [*lines, '', *_progress_lines(found), '', *_quality_lines(found), *_other_lines(found['other_purposes']), '',
            *_cost_lines(found)]


def lines(data):
    limits = '## 삭제 전 확인' if data['selection']['mode'] == 'full' else '## 조회 한계'
    title = cell(data['scope']) + (f" ({cell(data['scope_name'])})" if data['scope_name'] else '')
    return [f'# 검증 유지보수 운영 현황: {title}', '', *_selection_lines(data), '', *_storage_lines(data), '',
            *_sample_lines(data['samples']), '', *_weekly_lines(data['weekly']), '', *_indicator_lines(data['indicators']), '',
            limits, '',
            *(f'- {cell(warning)}' for warning in data['warnings'])]
