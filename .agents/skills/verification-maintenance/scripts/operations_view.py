"""Render the result of operations.inspect_runs as Korean Markdown. Every judgement is made there, none here."""

from comparison import cell
from operations import PARTS
from portfolio_view import table


STATUS = {'complete': '완료', 'incomplete': '미완료 종료', 'active': '진행 중', 'unsealed': '종료 이력 없음',
          'abandoned': '손상·중단으로 종료', 'unknown': '종료 기록 확인 불가'}
EVIDENCE = {'verified': '일치', 'missing': '없음', 'corrupt': '손상', 'unsupported': '다른 버전',
            'unverified': '대조 불가', 'active': '진행 중'}
REASONS = {'active': '진행 중', 'unsealed': '종료 이력에 없음', 'damaged': '손상 원인 미확인', 'defect': '미해결 결함',
           'failure': '해소되지 않은 실패', 'deferral': '보류 중인 후보', 'attestation': '이어 쓰는 직접 확인 근거',
           'reference': '환경별 마지막 완료 기준'}
DECISIONS = {'deployed': '최종 반영', 'unconfirmed': '채택 후보였으나 최종 미확인', 'rejected': '기각', 'deferred': '보류'}
INDEX = {'missing': '없음', 'unusable': '읽을 수 없음', 'stale': '종료 요약과 다름', 'current': '종료 요약 목록과 같음'}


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
    if chosen['mode'] == 'quick':
        lines.append('**빠른 조회**: 색인과 아직 색인에 없는 종료 요약만 읽었다. 실행 원본은 대조하지 않았다.')
    elif chosen['mode'] == 'limit':
        lines.append(f"**최근 {chosen['limit']}회 조회**: 표에 있는 실행만 원본과 대조했다. 나머지 {len(chosen['omitted'])}회의 "
                     '원본 상태는 미확인이다.')
    else:
        lines.append('**전체 조회**: 이 범위의 모든 실행을 남아 있는 원본과 대조했다.')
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
             f"- 범위 전체에 등록한 결함 {defects['registered']}건 · 미해결 {len(defects['unresolved'])}건"
             + (f" ({_listed(defects['unresolved'])})" if defects['unresolved'] else ''),
             *_incident_lines('실제로 검출한 결함', defects['detected']), *_incident_lines('놓친 결함', defects['missed']),
             f"- 보고한 사건 중 검출 비율: {_rate(defects['detection_rate'])}"
             + (' (검출과 미검출이 모두 보고되어야 계산)' if defects['detection_rate'] is None
                else ' (축소 뒤 회귀 제외, 보고하지 않은 결함은 포함되지 않음)'),
             f"- 최종 반영한 축소: 검사 {_number(reductions['tests'], '개')}",
             *_incident_lines('축소 뒤 보고한 회귀', reductions['regressions'])]
    if reductions['regressions']:
        lines += [f"  - {cell(row['id'])} 보고 전에 축소를 반영한 실행: {_listed(row['earlier_reductions']) or '집계한 실행에 없음'}"
                  for row in reductions['regressions']]
        lines.append('  - 시간 순서만 나타낸다. 축소가 원인이라는 뜻은 아니다.')
    return lines


def _net_lines(net):
    if net['net_ms'] is None:
        lines = ['- 순절감 시간: 미확인']
        for row in net['gaps']:
            lines.append(f"  - {row['reason']}" + (f": {_listed(row['items'])}" if row['items'] else ''))
    else:
        lines = [f"- 순절감 시간 {_number(net['net_ms'], ' ms')} = 실측 절감 {_number(net['saved_ms'], ' ms')} − "
                 f"유지보수 전체 경과 {_number(net['elapsed_ms'], ' ms')} ({len(net['runs'])}회, 기각·보류·미완료 포함)",
                 f"  - 절감 측정 기간 {net['start']} ~ {net['end']}. 기간이 끝나기 전에 시작한 모든 유지보수 실행의 경과를 뺐다."]
    if net['later']:
        lines.append(f"  - 측정 기간 뒤의 실행은 비교에서 제외: {_listed(net['later'])}")
    return lines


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
             f"- 기록된 누적 실측 절감 {_number(found['realized_ms'], ' ms')} (동일한 근거는 한 번만 포함)"]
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
            rows.append([cell(row['run']), ' · '.join(estimates) or '미확인',
                         _number(realized and realized['saved_ms'], ' ms'), proof])
        lines += ['', *table(['실행', '하루 절감 추정', '별도로 실측한 절감', '실측 근거'], rows), '',
                  '추정은 같은 횟수로 실행한다고 본 하루 값이고, 실측은 근거에 적힌 기간과 범위의 값이다. '
                  '누적 실측에는 서로 겹치지 않는 기간의 근거만 제출한다. 추정은 합산하지 않으며 미확인은 0이 아니다.']
    else:
        lines.append('- 절감: 추정과 실측 모두 미확인')
    return lines


def _indicator_lines(found):
    lines = ['## 운영 지표', '', f"종료한 실행 {found['sealed']}회 기준이며 진행 중인 실행은 제외한다."]
    if found['unrecorded']:
        lines.append(f"{len(found['unrecorded'])}회는 운영 기록이 없어 판정·중단·재개·사건 집계에서 빠졌다: {_listed(found['unrecorded'])}")
    return [*lines, '', *_progress_lines(found), '', *_quality_lines(found), '', *_cost_lines(found)]


def lines(data):
    limits = '## 삭제 전 확인' if data['selection']['mode'] == 'full' else '## 조회 한계'
    return [f"# 검증 유지보수 운영 현황: {cell(data['scope'])}", '', *_selection_lines(data), '', *_storage_lines(data), '',
            *_indicator_lines(data['indicators']), '', limits, '', *(f'- {cell(warning)}' for warning in data['warnings'])]
