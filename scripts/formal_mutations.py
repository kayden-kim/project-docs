"""Judge injected-defect (mutation) runs against the normal results of a coverage report."""

import re

if __package__:
    from .formal_contract import STATUSES, fields, text
else:
    from formal_contract import STATUSES, fields, text

AXES = ('design', 'properties')
VERDICTS = ('detected', 'survived', 'inconclusive', 'not_run')


def _judge(key, record, result, expected, used_evidence, *, policy=None, allow_unit=False):
    """Apply the same baseline, failure and evidence rules to either side of a comparison."""
    current = result is not None and (result['run']['origin'] != 'previous' or result['status'] == 'failed')
    normal = result['status'] if current else 'not_run'
    status = 'not_run'
    if record is not None:
        required = {'status', 'evidence', 'baseline_run'}
        if record.get('status') == 'failed':
            required.add('failure')
        if record.get('status') != 'not_run':
            if policy is not None:
                required.update(('log_hash', 'mutant_hash', 'duration_ns'))
            elif 'log_hash' in record:
                required.add('log_hash')
        fields(record, required, {'unit'} if allow_unit else set(), key)
        for name in required - {'duration_ns'}:
            text(record[name], f'{key}.{name}')
        status = record['status']
        if status not in STATUSES:
            raise ValueError(f'{key}.status: {STATUSES} 중 하나여야 합니다')
        for name in ('log_hash', 'mutant_hash'):
            if name in record and not re.fullmatch('[0-9a-f]{64}', record[name]):
                raise ValueError(f'{key}.{name}: 소문자 SHA-256 지문이 필요합니다')
        if result is not None and record['baseline_run'] != result['run']['id']:
            raise ValueError(f'{key}: baseline_run이 정상 검사의 실행 ID와 다릅니다')
        if status != 'not_run':
            if record['evidence'] in used_evidence:
                raise ValueError(f'{key}.evidence: 정상 검사나 다른 변이의 기록은 증거로 쓸 수 없습니다')
            used_evidence.add(record['evidence'])
            if policy is not None:
                elapsed = record['duration_ns']
                if type(elapsed) is not int or not 0 < elapsed < 2**63:
                    raise ValueError(f'{key}.duration_ns: 양의 64비트 정수 나노초가 필요합니다')
                if (timeout := policy.get('timeout_seconds')) and elapsed > timeout * 1_000_000_000:
                    raise ValueError(f'{key}: 제한 시간 초과는 not_run으로 기록하세요')
    else:
        record = {}

    if status == 'not_run':
        verdict, reason = 'not_run', record.get('evidence', '변이 실행 결과가 없습니다')
    elif normal != 'passed':
        verdict, reason = 'inconclusive', '같은 검사의 이번 정상 통과 결과가 없습니다'
    elif status == 'passed':
        verdict, reason = 'survived', '결함을 주입해도 검사가 통과했습니다'
    elif record['failure'] != expected:
        verdict, reason = 'inconclusive', '실패 서명이 예상과 다릅니다'
    else:
        verdict, reason = 'detected', None
    item = {'verdict': verdict, 'normal_status': normal, 'mutant_status': status,
            'evidence': None if status == 'not_run' else record['evidence'], 'reason': reason,
            'failure': record.get('failure'), 'baseline_run': record.get('baseline_run')}
    if policy is not None:
        item.update(duration_ns=record.get('duration_ns'), mutant_hash=record.get('mutant_hash'))
    return item


def _compare(pairs):
    """Compare complete commands in the same mutation-ID order, never just the successful runs."""
    groups = {name: [] for name in ('both', 'unit_only', 'generated_only', 'neither', 'incomplete')}
    for key, item in pairs.items():
        unit, generated = item['unit']['verdict'], item['verdict']
        if {unit, generated} - {'detected', 'survived'}:
            group = 'incomplete'
        elif unit == 'detected':
            group = 'both' if generated == 'detected' else 'unit_only'
        else:
            group = 'generated_only' if generated == 'detected' else 'neither'
        groups[group].append(key)

    costs = {'total': len(pairs), **groups, 'budget_ns': None, 'unit': None, 'generated': None}
    if groups['incomplete']:
        return costs

    # Stop counting when the next full command would exceed the shorter total. No skipping ahead.
    costs['budget_ns'] = budget = min(sum(item['unit']['duration_ns'] for item in pairs.values()),
                                      sum(item['duration_ns'] for item in pairs.values()))
    for name in ('unit', 'generated'):
        elapsed = detected = within = 0
        for item in pairs.values():
            row = item['unit'] if name == 'unit' else item
            elapsed += row['duration_ns']
            if row['verdict'] == 'detected':
                detected += 1
                within += elapsed <= budget
        costs[name] = {'duration_ns': elapsed, 'detected': detected, 'within_budget': within,
                       'ns_per_detection': elapsed / detected if detected else None}
    return costs


def summarize(catalog, runs, report):
    """Return per-axis detection counts and per-mutation verdicts without touching the report."""
    axes = {'design': report, 'properties': report['properties']}
    if not isinstance(catalog, dict):
        raise ValueError('변이 목록: 변이 ID별 객체가 필요합니다')
    for key, spec in catalog.items():
        text(key, '변이 ID')
        fields(spec, {'axis', 'target', 'check', 'description', 'expected'}, {'unit_check'}, key)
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
        if 'unit_check' in spec:
            unit = spec['unit_check']
            policy = report['check_policy']
            if (axis != 'properties' or unit not in rows[target]['checks']
                    or policy[spec['check']]['kind'] != 'generated' or policy[unit]['kind'] != 'test'):
                raise ValueError(f'{key}: 같은 구현 대상에 연결한 generated 검사와 test 단위 검사가 필요합니다')

    records = {}
    if runs is not None:
        fields(runs, {'revision', 'mutations'}, set(), '변이 실행 결과')
        if runs['revision'] != report['revision']:
            raise ValueError('규칙 목록과 변이 실행 결과의 revision이 다릅니다')
        records = runs['mutations']
        if not isinstance(records, dict):
            raise ValueError('mutations: 변이 ID별 객체가 필요합니다')
        if unknown := records.keys() - catalog.keys():
            raise ValueError(f'변이 목록에 없는 실행 결과: {sorted(unknown)}')

    used_evidence = {result['evidence'] for data in axes.values() for result in data['results'].values()}
    counts = {axis: dict.fromkeys(VERDICTS, 0) for axis in AXES}
    items, pairs, fingerprints = {}, {}, set()
    for key in sorted(catalog):
        spec = catalog[key]
        results = axes[spec['axis']]['results']
        timed = 'unit_check' in spec
        record = records.get(key)
        if key in records and not isinstance(record, dict):
            raise ValueError(f'{key}: 변이 실행 결과 객체가 필요합니다')
        unit = None
        if timed and record is not None and 'unit' in record:
            unit = record['unit']
            if not isinstance(unit, dict):
                raise ValueError(f'{key}.unit: 단위 검사 결과 객체가 필요합니다')

        check = spec['check']
        primary = _judge(key, record, results.get(check), spec['expected'], used_evidence,
                         policy=report['check_policy'][check] if timed else None, allow_unit=timed)
        counts[spec['axis']][primary['verdict']] += 1
        items[key] = {**spec, **primary}
        if timed:
            check = spec['unit_check']
            comparison = _judge(f'{key}.unit', unit, results.get(check), spec['expected'], used_evidence,
                                policy=report['check_policy'][check])
            hashes = {primary['mutant_hash'], comparison['mutant_hash']} - {None}
            if len(hashes) > 1:
                raise ValueError(f'{key}: 두 검사의 mutant_hash가 다릅니다')
            if hashes & fingerprints:
                raise ValueError(f'{key}: 같은 구현 변형을 다른 결함으로 중복 집계할 수 없습니다')
            fingerprints.update(hashes)
            items[key]['unit'] = comparison
            pairs[key] = items[key]

    summary = {}
    for axis, values in counts.items():
        total = sum(values.values())
        summary[axis] = {'total': total, **values,
                         'detected_percent': round(100 * values['detected'] / total, 2) if total else None}
    output = {'summary': summary, 'items': items}
    if pairs:
        output['comparison'] = _compare(pairs)
    return output
