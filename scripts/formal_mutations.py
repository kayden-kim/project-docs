"""Judge injected-defect (mutation) runs against the normal results of a coverage report."""

AXES = ('design', 'properties')
STATUSES = ('passed', 'failed', 'not_run')
VERDICTS = ('detected', 'survived', 'inconclusive', 'not_run')


def fields(item, required, where):
    if not isinstance(item, dict):
        raise ValueError(f'{where}: 객체가 필요합니다')
    missing = required - item.keys()
    unknown = item.keys() - required
    if missing or unknown:
        raise ValueError(f'{where}: 누락 {sorted(missing)}, 알 수 없는 필드 {sorted(unknown)}')


def text(value, where):
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f'{where}: 앞뒤 공백 없는 문자열이 필요합니다')


def summarize(catalog, runs, report):
    """Return per-axis detection counts and per-mutation verdicts without touching the report."""
    axes = {'design': report, 'properties': report['properties']}
    if not isinstance(catalog, dict):
        raise ValueError('변이 목록: 변이 ID별 객체가 필요합니다')
    for key, spec in catalog.items():
        text(key, '변이 ID')
        fields(spec, {'axis', 'target', 'check', 'description', 'expected'}, key)
        for name, value in spec.items():
            text(value, f'{key}.{name}')
        axis, target = spec['axis'], spec['target']
        if axis not in AXES:
            raise ValueError(f'{key}.axis: {AXES} 중 하나여야 합니다')
        rows = axes[axis]['boundaries' if '/' in target else 'rules']
        if target not in rows:
            raise ValueError(f'{key}: {axis} 목록에 없는 대상: {target}')
        if spec['check'] not in rows[target].get('checks', ()):
            raise ValueError(f"{key}: {axis}의 {target}에 연결한 검사가 아닙니다: {spec['check']}")

    records = {}
    if runs is not None:
        fields(runs, {'revision', 'mutations'}, '변이 실행 결과')
        if runs['revision'] != report['revision']:
            raise ValueError('규칙 목록과 변이 실행 결과의 revision이 다릅니다')
        records = runs['mutations']
        if not isinstance(records, dict):
            raise ValueError('mutations: 변이 ID별 객체가 필요합니다')
        if unknown := records.keys() - catalog.keys():
            raise ValueError(f'변이 목록에 없는 실행 결과: {sorted(unknown)}')

    used_evidence = {result['evidence'] for data in axes.values() for result in data['results'].values()}
    counts = {axis: dict.fromkeys(VERDICTS, 0) for axis in AXES}
    items = {}
    for key in sorted(catalog):
        spec = catalog[key]
        result = axes[spec['axis']]['results'].get(spec['check'])
        # Same rule as the report: an earlier pass is history, not this run's verdict.
        current = result is not None and (result['run']['origin'] != 'previous' or result['status'] == 'failed')
        normal = result['status'] if current else 'not_run'
        status, record = 'not_run', {}
        if key in records:
            record = records[key]
            required = {'status', 'evidence', 'baseline_run'}
            if isinstance(record, dict) and record.get('status') == 'failed':
                required.add('failure')
            fields(record, required, key)
            for name, value in record.items():
                text(value, f'{key}.{name}')
            status = record['status']
            if status not in STATUSES:
                raise ValueError(f'{key}.status: {STATUSES} 중 하나여야 합니다')
            if result is not None and record['baseline_run'] != result['run']['id']:
                raise ValueError(f'{key}: baseline_run이 정상 검사의 실행 ID와 다릅니다')
            if status != 'not_run':
                if record['evidence'] in used_evidence:
                    raise ValueError(f'{key}.evidence: 정상 검사나 다른 변이의 기록은 증거로 쓸 수 없습니다')
                used_evidence.add(record['evidence'])

        if status == 'not_run':
            verdict, reason = 'not_run', record.get('evidence', '변이 실행 결과가 없습니다')
        elif normal != 'passed':
            verdict, reason = 'inconclusive', '같은 검사의 이번 정상 통과 결과가 없습니다'
        elif status == 'passed':
            verdict, reason = 'survived', '결함을 주입해도 검사가 통과했습니다'
        elif record['failure'] != spec['expected']:
            verdict, reason = 'inconclusive', '실패 서명이 예상과 다릅니다'
        else:
            verdict, reason = 'detected', None
        counts[spec['axis']][verdict] += 1
        items[key] = {**spec, 'verdict': verdict, 'normal_status': normal, 'mutant_status': status,
                      'evidence': None if status == 'not_run' else record['evidence'], 'reason': reason,
                      'failure': record.get('failure'), 'baseline_run': record.get('baseline_run')}

    summary = {}
    for axis, values in counts.items():
        total = sum(values.values())
        summary[axis] = {'total': total, **values,
                         'detected_percent': round(100 * values['detected'] / total, 2) if total else None}
    return {'summary': summary, 'items': items}
