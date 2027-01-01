"""Judge injected-defect (mutation) runs against the normal results of a coverage report."""

import re
from statistics import median

if __package__:
    from .formal_contract import STATUSES, fields, text
else:
    from formal_contract import STATUSES, fields, text

AXES = ('design', 'properties')
VERDICTS = ('detected', 'survived', 'inconclusive', 'not_run')
SIDES = ('unit', 'generated')
ORDERS = ('unit_first', 'generated_first')


def execution_header(run_id, execution_id, mutation, number, check, mutant_hash, failure=None, failed_id=None):
    """The producer writes this JSON line before the original command output.

    A failure that names its failing test or predicate also binds both observations to the log.
    """
    header = {'run_id': run_id, 'execution_id': execution_id, 'mutation': mutation,
              'round': number, 'check': check, 'mutant_hash': mutant_hash}
    if failed_id is not None:
        header.update(failure=failure, failed_id=failed_id)
    return header


def _witnesses(row, policy, check, identified):
    """IDs allowed to report this failure.

    A protected or compared failure must be identified, so it accepts only the row bindings or the single
    registered name. None means an uncompared optional report has nothing to compare against.
    """
    if bound := row.get('bindings', {}).get(check):
        return set(bound)
    names = policy.get('required_predicates' if policy['kind'] in ('model', 'proof') else 'test_ids', [])
    if identified:
        return set(names) if len(names) == 1 else set()
    return set(names) or None


def minimum_rounds(key, spec):
    minimum = spec.get('min_rounds', 1)
    if type(minimum) is not int or minimum < 1:
        raise ValueError(f'{key}.min_rounds: 양의 정수가 필요합니다')
    return minimum


def detection_problem(item):
    if item['verdict'] != 'detected':
        return f'필수 결함을 검출하지 못했습니다 ({item["verdict"]})'
    if rounds := item.get('unmet_rounds'):
        return f'필수 결함을 검출하지 못한 회차 {rounds}'
    declared = 1 + len(item.get('repeats', ()))
    if declared < item.get('min_rounds', 1):
        return f"필수 검출 회차 부족 ({declared} < min_rounds {item['min_rounds']})"
    return None


def _judge(key, record, check, result, expected, used_evidence, *, row, policy, protected, paired,
           allow_unit=False):
    """Apply the same binding, baseline, failure and evidence rules to either side of a comparison.

    One batch gives every check the same run ID, so a record also names its check and normal input.
    """
    timed = paired or 'timeout_seconds' in policy
    current = result is not None and (result['run']['origin'] != 'previous' or result['status'] == 'failed')
    normal = result['status'] if current else 'not_run'
    status = 'not_run'
    if record is not None:
        required = {'status', 'evidence', 'check', 'baseline_run', 'baseline_input_hash'}
        if record.get('status') == 'failed':
            required.add('failure')
            required.update(record.keys() & {'failed_id'})
        if record.get('status') != 'not_run':
            if 'execution_id' in record:
                required.update(('execution_id', 'mutant_hash', 'log_hash'))
            if paired:
                required.update(('log_hash', 'mutant_hash'))
            else:
                required.update(record.keys() & {'log_hash', 'mutant_hash'})
            if timed:
                required.add('duration_ns')
        fields(record, required, {'unit'} if allow_unit else set(), key)
        for name in required - {'duration_ns'}:
            text(record[name], f'{key}.{name}')
        status = record['status']
        if status not in STATUSES:
            raise ValueError(f'{key}.status: {STATUSES} 중 하나여야 합니다')
        for name in ('log_hash', 'mutant_hash', 'baseline_input_hash'):
            if name in record and not re.fullmatch('[0-9a-f]{64}', record[name]):
                raise ValueError(f'{key}.{name}: 소문자 SHA-256 지문이 필요합니다')
        if record['check'] != check:
            raise ValueError(f'{key}.check: 변이 목록에 연결한 검사와 다릅니다: {check}')
        if result is not None:
            if record['baseline_run'] != result['run']['id']:
                raise ValueError(f'{key}: baseline_run이 정상 검사의 실행 ID와 다릅니다')
            if record['baseline_input_hash'] != result['run']['input_hash']:
                raise ValueError(f'{key}: baseline_input_hash가 정상 검사의 입력 지문과 다릅니다')
        if status != 'not_run':
            if record['evidence'] in used_evidence:
                raise ValueError(f'{key}.evidence: 정상 검사나 다른 변이의 기록은 증거로 쓸 수 없습니다')
            used_evidence.add(record['evidence'])
            if timed:
                elapsed = record['duration_ns']
                if type(elapsed) is not int or not 0 < elapsed < 2**63:
                    raise ValueError(f'{key}.duration_ns: 양의 64비트 정수 나노초가 필요합니다')
                if (timeout := policy.get('timeout_seconds')) and elapsed > timeout * 1_000_000_000:
                    raise ValueError(f'{key}: 제한 시간 초과는 not_run으로 기록하세요')
    else:
        record = {}

    # A detection that enters a cost comparison is identified like a protected one, without becoming mandatory.
    identified = protected or paired
    witnesses = _witnesses(row, policy, check, identified)
    failed_id = record.get('failed_id')
    if status == 'not_run':
        verdict, reason = 'not_run', record.get('evidence', '변이 실행 결과가 없습니다')
    elif normal != 'passed':
        verdict, reason = 'inconclusive', '같은 검사의 이번 정상 통과 결과가 없습니다'
    elif status == 'passed':
        verdict, reason = 'survived', '결함을 주입해도 검사가 통과했습니다'
    elif record['failure'] != expected:
        verdict, reason = 'inconclusive', '실패 서명이 예상과 다릅니다'
    elif identified and not witnesses:
        verdict, reason = 'inconclusive', '대상 행에 실패를 확인할 bindings가 없습니다'
    elif identified and failed_id is None:
        verdict, reason = 'inconclusive', '실패한 시험 또는 명제의 failed_id가 없습니다'
    elif failed_id is not None and witnesses is not None and failed_id not in witnesses:
        verdict, reason = 'inconclusive', f'failed_id가 대상 행에 연결한 시험 또는 명제가 아닙니다: {failed_id}'
    else:
        verdict, reason = 'detected', None
    item = {'verdict': verdict, 'normal_status': normal, 'mutant_status': status,
            'evidence': None if status == 'not_run' else record['evidence'], 'reason': reason,
            'failure': record.get('failure'), 'failed_id': failed_id, 'check': check,
            'baseline_run': record.get('baseline_run'), 'baseline_input_hash': record.get('baseline_input_hash')}
    if 'execution_id' in record:
        item.update(execution_id=record['execution_id'], log_hash=record['log_hash'])
    if paired or 'mutant_hash' in record:
        item['mutant_hash'] = record.get('mutant_hash')
    if timed:
        item['duration_ns'] = record.get('duration_ns')
    return item


def _attempt(label, records, key, spec, results, policies, used_evidence, *, row, protected):
    """Judge one recorded run of a defect: its check and, for a comparison, the unit check beside it."""
    record = records.get(key)
    if key in records and not isinstance(record, dict):
        raise ValueError(f'{label}: 변이 실행 결과 객체가 필요합니다')
    paired = 'unit_check' in spec
    unit = None
    if paired and record is not None and 'unit' in record:
        unit = record['unit']
        if not isinstance(unit, dict):
            raise ValueError(f'{label}.unit: 단위 검사 결과 객체가 필요합니다')

    check = spec['check']
    item = _judge(label, record, check, results.get(check), spec['expected'], used_evidence,
                  row=row, policy=policies[check], protected=protected, paired=paired, allow_unit=paired)
    if paired:
        check = spec['unit_check']
        item['unit'] = _judge(f'{label}.unit', unit, check, results.get(check), spec['expected'], used_evidence,
                              row=row, policy=policies[check], protected=protected, paired=True)
    return item


def _outcome(item):
    unit, generated = item['unit']['verdict'], item['verdict']
    if {unit, generated} - {'detected', 'survived'}:
        return 'incomplete'
    if unit == 'detected':
        return 'both' if generated == 'detected' else 'unit_only'
    return 'generated_only' if generated == 'detected' else 'neither'


def _side(item, side):
    return item['unit'] if side == 'unit' else item


def _cost(run, side, budget):
    # Stop counting when the next full command would exceed the budget. No skipping ahead.
    elapsed = detected = within = 0
    for item in run:
        row = _side(item, side)
        elapsed += row['duration_ns']
        if row['verdict'] == 'detected':
            detected += 1
            within += elapsed <= budget
    return {'duration_ns': elapsed, 'detected': detected, 'within_budget': within,
            'ns_per_detection': elapsed / detected if detected else None}


def _compare(pairs, order):
    """Compare complete commands in the same mutation-ID order, never just the successful runs.

    order is None for a single run. A repeated measurement aggregates each declared round by itself and takes
    medians only when every round judged every defect and all rounds agree on who detected it.
    """
    runs = [list(pairs.values())]
    if order is not None:
        runs += [[item['repeats'][index] for item in pairs.values()] for index in range(len(order) - 1)]
    outcomes = [[_outcome(item) for item in run] for run in runs]
    groups = {name: [] for name in ('both', 'unit_only', 'generated_only', 'neither', 'incomplete')}
    mixed = []
    for key, seen in zip(pairs, zip(*outcomes)):
        group = seen[0]
        if 'incomplete' in seen:
            group = 'incomplete'
        elif len(set(seen)) > 1:
            group = 'incomplete'
            mixed.append(key)
        groups[group].append(key)

    costs = {'total': len(pairs), **groups, 'budget_ns': None, 'unit': None, 'generated': None}
    samples = [dict.fromkeys(SIDES) for _ in runs]
    if not groups['incomplete']:
        # One budget for both sides and every round: the shorter median total.
        costs['budget_ns'] = budget = min(median(sum(_side(item, side)['duration_ns'] for item in run) for run in runs)
                                          for side in SIDES)
        samples = [{side: _cost(run, side, budget) for side in SIDES} for run in runs]
        for side in SIDES:
            detected = samples[0][side]['detected']  # Equal in every round, checked above.
            costs[side] = {
                'duration_ns': median(sample[side]['duration_ns'] for sample in samples),
                'detected': detected,
                'within_budget': median(sample[side]['within_budget'] for sample in samples),
                'ns_per_detection': (median(sample[side]['ns_per_detection'] for sample in samples)
                                     if detected else None)}
    if order is not None:
        costs['mixed'] = mixed
        costs['rounds'] = [
            {'order': first, 'incomplete': [key for key, outcome in zip(pairs, seen) if outcome == 'incomplete'],
             **sample}
            for first, seen, sample in zip(order, outcomes, samples)]
    return costs


def summarize(catalog, runs, report):
    """Return per-axis detection counts and per-mutation verdicts without touching the report.

    Counts use the first round. Track missed primary detections separately from the unit comparison.
    """
    axes = {'design': report, 'properties': report['properties']}
    if not isinstance(catalog, dict):
        raise ValueError('변이 목록: 변이 ID별 객체가 필요합니다')
    protected = set(report['protection']['mutations'])
    if missing := protected - catalog.keys():
        raise ValueError(f'protection.mutations: 등록하지 않은 변형: {sorted(missing)}')
    for key, spec in catalog.items():
        text(key, '변이 ID')
        fields(spec, {'axis', 'target', 'check', 'description', 'expected'}, {'unit_check', 'min_rounds'}, key)
        for name, value in spec.items():
            if name == 'min_rounds':
                if key not in protected:
                    raise ValueError(f'{key}.min_rounds: protection.mutations에 지정한 변형에만 사용할 수 있습니다')
                minimum_rounds(key, spec)
            else:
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

    records, order, repeats = {}, None, []
    if runs is not None:
        fields(runs, {'revision', 'mutations'}, {'run_id', 'rounds', 'repeats'}, '변이 실행 결과')
        if 'run_id' in runs:
            text(runs['run_id'], '변이 실행 결과.run_id')
        if runs['revision'] != report['revision']:
            raise ValueError('규칙 목록과 변이 실행 결과의 revision이 다릅니다')
        records = runs['mutations']
        if not isinstance(records, dict):
            raise ValueError('mutations: 변이 ID별 객체가 필요합니다')
        if unknown := records.keys() - catalog.keys():
            raise ValueError(f'변이 목록에 없는 실행 결과: {sorted(unknown)}')
        if 'rounds' in runs or 'repeats' in runs:
            order, repeats = runs.get('rounds'), runs.get('repeats', [])
            paired = any('unit_check' in spec for spec in catalog.values())
            orders = ORDERS if paired else ('check_only',)
            if not catalog or not isinstance(order, list) or len(order) < 2 or any(first not in orders for first in order):
                raise ValueError(f'rounds: 등록된 변형에 대해 {orders} 중 하나를 회차마다 2개 이상 선언해야 합니다')
            if not isinstance(repeats, list) or len(repeats) >= len(order) or not all(
                    isinstance(repeat, dict) for repeat in repeats):
                raise ValueError('repeats: 2회차부터의 변이 ID별 객체를 rounds의 회차 안에서 적어야 합니다')
            for repeat in repeats:
                if unknown := repeat.keys() - catalog.keys():
                    raise ValueError(f'repeats: 변이 목록에 없는 실행 결과: {sorted(unknown)}')
            # Missing rounds must remain visible both to the protection gate and to cost comparisons.
            repeats = repeats + [{}] * (len(order) - 1 - len(repeats))

    used_evidence = {result['evidence'] for data in axes.values() for result in data['results'].values()}
    counts = {axis: dict.fromkeys(VERDICTS, 0) for axis in AXES}
    items, pairs, fingerprints = {}, {}, set()
    executions = set()
    for key in sorted(catalog):
        spec = catalog[key]
        results = axes[spec['axis']]['results']
        policies = report['check_policy']
        target = spec['target']
        bound = {'row': axes[spec['axis']]['boundaries' if '/' in target else 'rules'][target],
                 'protected': key in protected}
        item = items[key] = {**spec, **_attempt(key, records, key, spec, results, policies, used_evidence, **bound)}
        counts[spec['axis']][item['verdict']] += 1
        attempts = [item]
        if order is not None:
            item['repeats'] = [_attempt(f'repeats[{index}].{key}', repeat, key, spec, results, policies, used_evidence,
                                        **bound)
                               for index, repeat in enumerate(repeats)]
            attempts.extend(item['repeats'])
            item['unmet_rounds'] = [number for number, attempt in enumerate(attempts, 1)
                                    if attempt['verdict'] != 'detected']
        hashes = {attempt.get('mutant_hash') for attempt in attempts if attempt['mutant_status'] != 'not_run'}
        if key in protected and None in hashes:
            raise ValueError(f'{key}: 실행한 보호 변형에는 mutant_hash가 필요합니다')
        for number, attempt in enumerate(attempts, 1):
            for row in (attempt, attempt.get('unit')):
                if not row or row['mutant_status'] == 'not_run':
                    continue
                if key not in protected and 'unit_check' not in spec and 'execution_id' not in row:
                    continue
                label = f"{key} {number}회차 {row['check']}"
                if 'run_id' not in runs:
                    raise ValueError(f'{label}: 결함 주입 결과에 run_id가 필요합니다')
                execution = text(row.get('execution_id'), f'{label}.execution_id')
                if execution in executions:
                    raise ValueError(f'{label}: 다른 실행과 중복된 execution_id입니다')
                executions.add(execution)
        if 'unit_check' in spec:
            hashes.update(attempt['unit']['mutant_hash'] for attempt in attempts
                          if attempt['unit']['mutant_status'] != 'not_run')
        if len(hashes) > 1:
            raise ValueError(f'{key}: 같은 변형의 모든 검사와 회차에서 mutant_hash가 같아야 합니다')
        if 'unit_check' not in spec:
            continue
        if hashes & fingerprints:
            raise ValueError(f'{key}: 같은 구현 변형을 다른 결함으로 중복 집계할 수 없습니다')
        fingerprints.update(hashes)
        pairs[key] = item

    summary = {}
    for axis, values in counts.items():
        total = sum(values.values())
        summary[axis] = {'total': total, **values,
                         'detected_percent': round(100 * values['detected'] / total, 2) if total else None}
    output = {'summary': summary, 'items': items}
    if protected:
        output['unmet'] = [key for key in sorted(protected) if detection_problem(items[key])]
    if pairs:
        output['comparison'] = _compare(pairs, order)
    return output
