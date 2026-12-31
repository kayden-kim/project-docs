# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1", "markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Aggregate reviewed formal coverage mappings, independently of verifier outcomes."""

import argparse
import json
import math
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path


LEVELS = ('direct', 'partial', 'none', 'unclassified')
STATUSES = ('passed', 'failed', 'not_run')
MINIMUM_FIELDS = {'cases', 'depth_limit', 'sequence_limit', 'concurrency'}
DEFAULT_OUTPUT = Path('.work/reports/formal-coverage/summary.json')


def unique_keys(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f'중복 키: {key}')
        data[key] = value
    return data


def read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_keys)
    except ValueError as error:
        raise ValueError(f'{path}: {error}') from error


def fields(item, required, optional, where):
    if not isinstance(item, dict):
        raise ValueError(f'{where}: 객체가 필요합니다')
    missing = required - item.keys()
    unknown = item.keys() - required - optional
    if missing or unknown:
        raise ValueError(f'{where}: 누락 {sorted(missing)}, 알 수 없는 필드 {sorted(unknown)}')


def text(value, where):
    if not isinstance(value, str) or not value.strip() or value.strip() != value:
        raise ValueError(f'{where}: 앞뒤 공백 없는 문자열이 필요합니다')
    return value


def adopted_scenarios(root):
    """Use the same spec files, local IDs and partial adoption rules as docs-check."""
    specs = root / 'docs/specs'
    if not specs.is_dir():
        return {}
    from docs_check import collect_traces, is_project_doc, project_files

    def invalid(path, line, message):
        raise ValueError(f'{path.relative_to(root).as_posix()}:{line}: {message}')

    entries = {}
    markdown, _ = project_files(root)
    for path in markdown:
        if path.is_relative_to(specs) and is_project_doc(path):
            collect_traces(root, path, False, entries, invalid)
    return {
        f'{path.relative_to(specs).as_posix()}:{ident}':
            {name: cell.content.strip() for name, cell in entry.row.cells.items()}
        for (path, ident), entry in entries.items() if entry.adopted
    }


def unique_ids(values, where):
    if not isinstance(values, list):
        raise ValueError(f'{where}: ID 배열이 필요합니다')
    for value in values:
        text(value, where)
    if len(set(values)) != len(values):
        raise ValueError(f'{where}: 중복 ID')
    return sorted(values)


def inventory(data, implementation=False):
    fields(data, {'revision', 'rules'}, {'scenario_exclusions', 'protection', 'mutations', 'minimums'}, '목록')
    text(data['revision'], 'revision')
    rows = {'rules': {}, 'boundaries': {}}

    def collect(items, parent=None):
        group = 'rules' if parent is None else 'boundaries'
        if not isinstance(items, list):
            raise ValueError(f'{parent or group}: {group}는 배열이어야 합니다')
        for index, item in enumerate(items):
            where = f'{parent or group}[{index}]'
            required = {'id', 'description', 'coverage'}
            optional = {'checks', 'note', 'properties', 'scenarios'}
            if parent is None:
                required.add('source')
                optional.update(('boundaries', 'basis'))
            fields(item, required, optional, where)
            for key in required:
                text(item[key], f'{where}.{key}')
            name = item['id']
            if '/' in name:
                raise ValueError(f'{where}: ID에는 /를 쓸 수 없습니다')
            key = name if parent is None else f'{parent}/{name}'
            if key in rows[group]:
                raise ValueError(f'중복 ID: {key}')
            original = item
            if implementation:
                item = original.get('properties', {'coverage': 'unclassified', 'note': '구현 대응 미분류'})
                fields(item, {'coverage'}, {'checks', 'note'}, f'{key}.properties')
            level = item['coverage']
            if level not in (*LEVELS, 'not_applicable'):
                raise ValueError(f'{key}: 알 수 없는 대응 수준')
            if level != 'direct' or 'note' in item:
                text(item.get('note'), f'{key}.note')
            checks = unique_ids(item.get('checks', []), f'{key}.checks')
            if bool(checks) != (level in ('direct', 'partial')):
                raise ValueError(f'{key}: 직접·부분 대응에만 비어 있지 않은 checks 배열이 필요합니다')
            row = {k: v for k, v in item.items() if k not in ('boundaries', 'checks', 'properties')}
            if not implementation:
                if parent is None:
                    row['scenarios'] = unique_ids(item.get('scenarios'), f'{key}.scenarios')
                    if not row['scenarios'] or 'basis' in item:
                        text(item.get('basis'), f'{key}.basis')
                elif 'scenarios' in item:
                    refs = unique_ids(item['scenarios'], f'{key}.scenarios')
                    if not refs or not set(refs).issubset(rows['rules'][parent]['scenarios']):
                        raise ValueError(f'{key}: 상위 규칙에 연결한 시나리오 중 하나 이상을 지정하세요')
                    row['scenarios'] = refs
            if checks:
                row['checks'] = checks
            rows[group][key] = row
            if parent is None:
                collect(original.get('boundaries', []), key)

    collect(data['rules'])
    return rows


def validate_counts(item, key):
    status = item['status']
    if status not in STATUSES:
        raise ValueError(f'{key}: status는 {STATUSES} 중 하나여야 합니다')
    collected, executed, skipped = (item[k] for k in ('collected', 'executed', 'skipped'))
    if any(type(n) is not int or n < 0 for n in (collected, executed, skipped)) or executed + skipped > collected:
        raise ValueError(f'{key}: 수집·실행·건너뛰기 건수가 올바르지 않습니다')
    if (status == 'passed' and (not executed or executed != collected)) or (status == 'failed' and not executed):
        raise ValueError(f'{key}: 검사 누락 또는 0건을 통과·반례로 보고할 수 없습니다')
    if status == 'not_run' or 'reason' in item:
        text(item.get('reason'), f'{key}.reason')
    if 'replay' in item:
        text(item['replay'], f'{key}.replay')


def validate_minimums(minimums):
    if not isinstance(minimums, dict):
        raise ValueError('minimums: 검사 ID별 최소 조건이 필요합니다')
    for check, limits in minimums.items():
        text(check, 'minimums')
        fields(limits, set(), MINIMUM_FIELDS, f'minimums.{check}')
        if not limits or any(type(value) is not int or value < 1 for value in limits.values()):
            raise ValueError(f'minimums.{check}: 하나 이상의 양의 정수 하한이 필요합니다')
    return minimums


def workload_problem(workload, minimums):
    # Optional telemetry is not a count of zero. Explicit zero never proves coverage.
    for name in ('cases', 'states'):
        if workload.get(name) == 0:
            return f'{name}: 실제 검사 0건'
    for name, minimum in minimums.items():
        if name not in workload:
            return f'{name}: 필수 통계 누락 (최소 {minimum})'
        if workload[name] < minimum:
            return f'{name}: 최소 조건 미달 ({workload[name]} < {minimum})'
    return ''


def validate_workload(data, key):
    fields(data, set(), MINIMUM_FIELDS | {'states', 'depth', 'bounds'}, f'{key}.workload')
    if not data:
        raise ValueError(f'{key}: 빈 탐색 통계입니다')
    for name, value in data.items():
        if name == 'bounds':
            text(value, f'{key}.bounds')
        elif type(value) is not int or value < 0:
            raise ValueError(f'{key}.{name}: 음수가 아닌 정수가 필요합니다')
    return data


def validate_evidence(result, key, revision, axis, minimums):
    fields(result, {'status', 'collected', 'executed', 'skipped', 'evidence', 'run'}, {'reason', 'replay'}, key)
    validate_counts(result, key)
    text(result['evidence'], f'{key}.evidence')
    run = result['run']
    fields(run, {'id', 'at', 'revision', 'scope', 'origin', 'observed', 'input_hash', 'log_hash'},
           {'duration_ms', 'workload'}, f'{key}.run')
    if 'duration_ms' in run:
        duration = run['duration_ms']
        if type(duration) not in (float, int) or duration < 0 or (type(duration) is float and not math.isfinite(duration)):
            raise ValueError(f'{key}: 실행 시간이 올바르지 않습니다')
    if 'workload' in run:
        validate_workload(run['workload'], key)
    if result['status'] == 'passed':
        if problem := workload_problem(run.get('workload', {}), minimums):
            raise ValueError(f'{key}: {problem}인 결과는 통과가 아닙니다')
    if run['scope'] != ('formal' if axis == 'results' else 'properties'):
        raise ValueError(f'{key}: 설계·기본 구현 결과를 다른 실행 범위로 대체할 수 없습니다')
    if run['origin'] == 'reused' and (axis != 'results' or result['status'] != 'passed'):
        raise ValueError(f'{key}: 통과한 설계 검사만 재사용할 수 있습니다')
    if run['revision'] != revision or run['origin'] not in ('executed', 'reused', 'previous'):
        raise ValueError(f'{key}: 실행 버전 또는 출처가 올바르지 않습니다')
    if type(run['observed']) is not bool or (not run['observed'] and run['origin'] != 'executed'):
        raise ValueError(f'{key}: 입력 관찰이 불완전한 결과는 재사용할 수 없습니다')
    for field in ('id', 'input_hash', 'log_hash', 'at'):
        text(run[field], f'{key}.run.{field}')
    if datetime.fromisoformat(run['at']).tzinfo is None:
        raise ValueError(f'{key}: 실행 시각에 시간대가 필요합니다')


def merge_results(parts, revision):
    merged = {'revision': revision, 'results': {}, 'properties': {}}
    for part in parts:
        fields(part, {'revision', 'results'}, {'properties', 'selection', 'metrics'}, '실행 결과')
        if 'selection' in part:
            selection = part['selection']
            fields(selection, {'mode', 'groups'}, set(), 'selection')
            groups = unique_ids(selection['groups'], 'selection.groups')
            if selection['mode'] not in ('all', 'subsystem', 'changed', 'no_changes'):
                raise ValueError('알 수 없는 실행 범위입니다')
            if selection['mode'] == 'no_changes':
                if groups or part['results'] or part.get('properties'):
                    raise ValueError('변경 없음 기록에 실행 결과가 있습니다')
            elif not groups:
                raise ValueError('선택한 구현 검사 묶음이 없습니다')
        if part['revision'] != revision:
            raise ValueError('규칙 목록과 실행 결과의 revision이 다릅니다')
        for axis in ('results', 'properties'):
            values = part.get(axis, {})
            if not isinstance(values, dict):
                raise ValueError(f'{axis}: 검사 ID별 객체가 필요합니다')
            if overlap := values.keys() & merged[axis].keys():
                raise ValueError(f'중복 검사 결과: {sorted(overlap)}')
            merged[axis].update(values)
    return merged


def verify_receipts(run, expected):
    """Local receipts have a current original. Remote receipts need an independent CI record."""
    checks = run['results'].keys() | run['properties'].keys()
    if expected is None:
        if not checks:
            return
        from formal import current_results
        current = current_results(run['revision'], explicit=True)
        for axis in ('results', 'properties'):
            for check, item in run[axis].items():
                if item != current[axis].get(check):
                    raise ValueError(f'{check}: 현재 입력과 마지막 실행 원본에 일치하는 결과가 아닙니다')
        return

    from formal_workspace import file_hash
    fields(expected, {'revision', 'checks'}, set(), '기대 실행')
    if expected['revision'] != run['revision']:
        raise ValueError('기대 실행과 규칙 목록의 revision이 다릅니다')
    fields(expected['checks'], checks, set(), '기대 실행 검사')
    root = Path.cwd().resolve()
    for axis in ('results', 'properties'):
        for check, item in run[axis].items():
            record = expected['checks'][check]
            fields(record, {'id', 'input_hash', 'log_hash'}, set(), check)
            if item['run']['origin'] == 'previous' or any(item['run'][k] != v for k, v in record.items()):
                raise ValueError(f'{check}: 기대한 실행 ID 또는 입력·로그 지문과 다릅니다')
            if any(not re.fullmatch('[0-9a-f]{64}', record[k]) for k in ('input_hash', 'log_hash')):
                raise ValueError(f'{check}: SHA-256 지문이 필요합니다')
            path = Path(item['evidence'])
            if path.anchor or not path.resolve().is_relative_to(root) or not path.is_file():
                raise ValueError(f'{check}: 저장소 안의 실행 로그가 필요합니다')
            if file_hash(path) != record['log_hash']:
                raise ValueError(f'{check}: 실행 로그 지문 불일치')


def outcomes(data, revision, checks, axis, minimums):
    if data is None:
        return {}
    fields(data, {'revision', 'results'}, {'properties'}, '실행 결과')
    if data['revision'] != revision:
        raise ValueError('규칙 목록과 실행 결과의 revision이 다릅니다')
    results = data.get(axis, {})
    if not isinstance(results, dict):
        raise ValueError('results는 검사 ID별 객체여야 합니다')
    for key, result in results.items():
        if key not in checks:
            raise ValueError(f'목록에 없는 검사: {key}')
        validate_evidence(result, key, revision, axis, minimums.get(key, {}))
    return results


def summarize(rows):
    coverage = Counter(row['coverage'] for row in rows.values())
    status = Counter(row['status'] for row in rows.values())
    applicable = len(rows) - coverage['not_applicable']
    extra = ('not_applicable',) if coverage['not_applicable'] else ()
    return {
        'total': len(rows),
        'direct_percent': round(100 * coverage['direct'] / applicable, 2) if applicable else None,
        'coverage': {level: coverage[level] for level in (*LEVELS, *extra)},
        'status': {state: status[state] for state in (*STATUSES, 'unmapped', *extra)},
    }


def compare(old, new):
    changed = {}
    for key in sorted(old.keys() & new.keys()):
        diff = {field: [old[key].get(field), new[key].get(field)]
                for field in sorted(old[key].keys() | new[key].keys())
                if field != 'status' and old[key].get(field) != new[key].get(field)}
        if diff:
            changed[key] = diff
    return {'added': sorted(new.keys() - old.keys()), 'removed': sorted(old.keys() - new.keys()),
            'changed': changed}


def verdict(states):
    if 'failed' in states:
        return 'failed'
    if 'not_run' in states:
        return 'not_run'
    return 'passed' if states else 'unmapped'


def axis_report(data, results, baseline, implementation):
    groups = inventory(data, implementation)
    checks = {check for rows in groups.values() for row in rows.values() for check in row.get('checks', [])}
    evidence = outcomes(results, data['revision'], checks, 'properties' if implementation else 'results',
                        data.get('minimums', {}))
    # Keep historical evidence visible without counting an unselected pass as a fresh verdict.
    current = {key: item['status'] for key, item in evidence.items()
               if item['run']['origin'] != 'previous' or item['status'] == 'failed'}
    missing = sorted(checks - current.keys())
    for rows in groups.values():
        for row in rows.values():
            states = {current.get(key, 'not_run') for key in row.get('checks', [])}
            row['status'] = 'not_applicable' if row['coverage'] == 'not_applicable' else verdict(states)
    result = {'revision': data['revision'], 'summary': {k: summarize(v) for k, v in groups.items()},
              'missing_results': missing, 'results': evidence, **groups}
    if baseline is not None:
        old = inventory(baseline, implementation)
        result['comparison'] = {'revision': baseline['revision'],
                                **{k: compare(old[k], rows) for k, rows in groups.items()}}
    return result


def scenario_report(data, axes, adopted, tests):
    scenarios = {tag: {'spec': spec, 'review': 'unreviewed', 'rules': {}, 'tests': {}}
                 for tag, spec in adopted.items()}

    def scenario(tag, where):
        if tag not in scenarios:
            raise ValueError(f'{where}: 존재하지 않거나 채택되지 않은 시나리오: {tag}')
        return scenarios[tag]

    exclusions = data.get('scenario_exclusions', {})
    if not isinstance(exclusions, dict):
        raise ValueError('scenario_exclusions는 시나리오별 제외 사유 객체여야 합니다')
    for tag, note in exclusions.items():
        entry = scenario(tag, 'scenario_exclusions')
        entry.update(review='not_applicable', note=text(note, tag))

    design = axes['design']
    for group in ('rules', 'boundaries'):
        for key, row in design[group].items():
            tags = row.get('scenarios')
            if tags is None:
                tags = design['rules'][key.split('/')[0]]['scenarios']
            for tag in tags:
                entry = scenario(tag, key)
                if tag in exclusions:
                    raise ValueError(f'{tag}: 검증 규칙 연결과 대상 제외를 동시에 지정할 수 없습니다')
                entry['review'] = 'linked'
                entry['rules'][key] = {
                    axis: {k: result[group][key][k] for k in ('coverage', 'status', 'checks')
                           if k in result[group][key]}
                    for axis, result in axes.items()
                }

    if tests is not None:
        fields(tests, {'revision', 'tests'}, set(), '일반 테스트')
        if tests['revision'] != data['revision'] or not isinstance(tests['tests'], dict):
            raise ValueError('일반 테스트에는 목록과 같은 revision과 테스트 ID별 tests 객체가 필요합니다')
        for name, test in tests['tests'].items():
            text(name, '테스트 ID')
            fields(test, {'scenarios', 'status', 'evidence'}, set(), name)
            tags = unique_ids(test['scenarios'], f'{name}.scenarios')
            if not tags or test['status'] not in STATUSES:
                raise ValueError(f'{name}: 연결한 시나리오와 유효한 테스트 결과가 필요합니다')
            text(test['evidence'], f'{name}.evidence')
            for tag in tags:
                scenario(tag, name)['tests'][name] = test['status']
    for entry in scenarios.values():
        entry['test_status'] = verdict(entry['tests'].values()) if tests is not None else 'not_reported'

    counts = Counter(entry['review'] for entry in scenarios.values())
    total = len(scenarios)
    summary = {'total': total, 'linked': counts['linked'], 'not_applicable': counts['not_applicable'],
               'unreviewed': counts['unreviewed'],
               'reviewed_percent': round(100 * (total - counts['unreviewed']) / total, 2) if total else None}
    return {'scenario_summary': summary, 'scenarios': scenarios,
            'test_results': tests['tests'] if tests is not None else None}


def scenario_changes(previous, current):
    """A changed acceptance row needs review even when its rule and check IDs are stable."""
    if not isinstance(previous, dict) or not isinstance(previous.get('scenarios'), dict):
        raise ValueError('--scenario-baseline에는 이전 시나리오 집계 보고서가 필요합니다')
    old = previous['scenarios']
    changes = {}
    for tag in sorted(old.keys() | current.keys()):
        before, after = old.get(tag), current.get(tag)
        if tag in old and (not isinstance(before, dict) or not isinstance(before.get('spec'), dict)
                           or not isinstance(before.get('rules'), dict)):
            raise ValueError(f'이전 보고서의 시나리오가 올바르지 않습니다: {tag}')
        if before and after and before['spec'] == after['spec']:
            continue
        kind = 'added' if not before else 'removed' if not after else 'changed'
        # Keep former checks visible when the mapping was deleted or replaced.
        affected = {'rules': set(), 'design': set(), 'properties': set()}
        for entry in (before, after):
            if not entry:
                continue
            for key, mapping in entry['rules'].items():
                affected['rules'].add(key)
                for axis in ('design', 'properties'):
                    if not isinstance(mapping, dict) or not isinstance(mapping.get(axis), dict):
                        raise ValueError(f'{tag}: 이전 보고서의 {key}.{axis} 연결이 올바르지 않습니다')
                    affected[axis].update(unique_ids(mapping[axis].get('checks', []), f'{key}.{axis}.checks'))
        changes[tag] = {'change': kind, **{k: sorted(v) for k, v in affected.items()}}
    return changes


def report(data, results=None, baseline=None, *, adopted, tests=None, previous_report=None, mutations=None):
    minimums = validate_minimums(data.get('minimums', {})) if isinstance(data, dict) else {}
    design = axis_report(data, results, baseline, False)
    properties = axis_report(data, results, baseline, True)
    design_ids = set(design['results']) | set(design['missing_results'])
    property_ids = set(properties['results']) | set(properties['missing_results'])
    if overlap := design_ids & property_ids:
        raise ValueError(f'설계와 구현의 검사 ID 중복: {sorted(overlap)}')
    if unknown := minimums.keys() - design_ids - property_ids:
        raise ValueError(f'minimums: 규칙에 연결되지 않은 검사: {sorted(unknown)}')
    design['minimums'] = minimums
    design.update(scenario_report(data, {'design': design, 'properties': properties}, adopted, tests))
    protection = data.get('protection', {'rules': [], 'scenarios': []})
    fields(protection, {'rules', 'scenarios'}, set(), 'protection')
    design['protection'] = {}
    for group in ('rules', 'scenarios'):
        ids = unique_ids(protection[group], f'protection.{group}')
        if missing := set(ids) - design[group].keys():
            raise ValueError(f'protection.{group}: 현재 목록에 없는 보호 대상: {sorted(missing)}')
        design['protection'][group] = ids
    if previous_report is not None:
        design['scenario_changes'] = scenario_changes(previous_report, design['scenarios'])
    design['properties'] = properties
    if 'mutations' in data or mutations is not None:
        if __package__:
            from .formal_mutations import summarize as mutation_summary
        else:
            from formal_mutations import summarize as mutation_summary
        design['mutations'] = mutation_summary(data.get('mutations', {}), mutations, design)
    return design


def print_summary(result, axis):
    for group, title in [('rules', '규칙'), ('boundaries', '경계조건')]:
        summary = result['summary'][group]
        rate = summary['direct_percent']
        label = '해당 없음' if rate is None else f'{rate:.2f}%'
        print(f"{axis} {title} {summary['total']}개, 직접 대응률 {label} | {summary['coverage']} | {summary['status']}")
        if 'comparison' in result:
            delta = result['comparison'][group]
            print(f"  추가 {len(delta['added'])}, 삭제 {len(delta['removed'])}, 변경 {len(delta['changed'])}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inventory', type=Path, nargs='?', help='규칙 목록 (기본: formal-coverage.json)')
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument('--results', type=Path, action='append', help='이번 실행 결과 JSON (여러 파일은 옵션 반복)')
    sources.add_argument('--current', action='store_true', help='현재 입력과 일치하는 스킬별 실행 근거만 반영')
    parser.add_argument('--expected-runs', type=Path, help='외부 CI가 별도 제공한 검사별 실행 ID와 입력·로그 지문')
    parser.add_argument('--check', action='store_true', help='파일을 쓰지 않고 기존 보고서와 대조')
    parser.add_argument('--baseline', type=Path, help='비교할 이전 규칙 목록 JSON')
    parser.add_argument('--scenario-baseline', type=Path, help='시나리오 변경을 대조할 이전 집계 보고서')
    parser.add_argument('--guard', type=Path, help='이전 집계 보고서와 보호 규칙·필수 시나리오의 검증 범위 대조')
    parser.add_argument('--mutations', type=Path, help='격리한 결함 주입 결과를 정상 검사와 별도로 집계')
    parser.add_argument('--scenario-results', type=Path, help='시나리오 태그가 있는 일반 테스트 결과')
    parser.add_argument('--require-reviewed', action='store_true', help='미검토 시나리오가 있으면 종료 코드 1')
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument('--strict', action='store_true', help='검사 0건, 실패 또는 미실행이면 종료 코드 1')
    args = parser.parse_args(argv)
    results = args.results
    if (args.strict or args.guard) and not (results or args.current):
        parser.error('--strict와 --guard에는 --results 또는 --current가 필요합니다')
    if args.current and args.inventory:
        parser.error('--current는 작업 트리의 formal-coverage.json에만 쓸 수 있습니다')
    if args.expected_runs and not results:
        parser.error('--expected-runs에는 --results가 필요합니다')
    try:
        inputs = (args.inventory or Path('formal-coverage.json'), args.baseline, args.scenario_results,
                  args.scenario_baseline, args.guard, args.mutations, args.expected_runs, *(results or []))
        if any(path and path.resolve() == args.output.resolve() for path in inputs):
            raise ValueError('입력 파일을 보고서로 덮어쓸 수 없습니다')
        values = [read(path) if path else None for path in inputs]
        if any(path and value is None for path, value in zip(inputs, values)):
            raise ValueError('입력 파일은 null일 수 없습니다')
        data, previous, tests, previous_report, guard, mutations, expected, *parts = values
        sys.dont_write_bytecode = True
        adopted = adopted_scenarios(Path.cwd())
        run = None
        if args.current or parts:
            inventory(data)
            if args.current:
                from formal import current_results
                run = current_results(data['revision'])
            else:
                run = merge_results(parts, data['revision'])
        result = report(data, run, previous, adopted=adopted, tests=tests,
                        previous_report=previous_report, mutations=mutations)
        if parts:
            verify_receipts(run, expected)
        if guard is not None:
            from formal_guard import regressions
            result['regressions'] = regressions(guard, result)
        if args.check:
            if not args.output.is_file() or read(args.output) != result:
                print(f'formal-coverage: 보고서 누락 또는 불일치: {args.output}', file=sys.stderr)
                return 1
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'formal-coverage: {error}', file=sys.stderr)
        return 2
    print(f"formal-coverage: {result['revision']} → {args.output}")
    print_summary(result, '설계')
    print_summary(result['properties'], '구현')
    counts = result['scenario_summary']
    print(f"채택 시나리오 {counts['total']}개: 연결 {counts['linked']}, 대상 외 {counts['not_applicable']}, "
          f"미검토 {counts['unreviewed']}")
    for tag, entry in result['scenarios'].items():
        if entry['review'] == 'unreviewed':
            print(f'  미검토: {tag}')
    for tag, delta in result.get('scenario_changes', {}).items():
        print(f"  {delta['change']} {tag}: 규칙 {delta['rules']}, 설계 {delta['design']}, 구현 {delta['properties']}")
    if tests is not None:
        print(f"일반 테스트: {dict(Counter(item['status'] for item in tests['tests'].values()))}")
    if 'mutations' in result:
        for axis, label in [('design', '설계'), ('properties', '구현')]:
            stats = result['mutations']['summary'][axis]
            rate = stats['detected_percent']
            percentage = '해당 없음' if rate is None else f'{rate:.2f}%'
            print(f"{label} 결함 주입 {stats['total']}개: 검출 {stats['detected']} ({percentage}), "
                  f"미검출 {stats['survived']}, 판정 불가 {stats['inconclusive']}, 미실행 {stats['not_run']}")
    if result.get('regressions'):
        for violation in result['regressions']:
            print(f'보호 기준 위반: {violation}', file=sys.stderr)
        return 1
    if args.require_reviewed and counts['unreviewed']:
        return 1
    if args.strict:
        if tests is not None and (not tests['tests'] or any(item['status'] != 'passed' for item in tests['tests'].values())):
            return 1
        axes = (result, result['properties'])
        if not any(axis['results'] for axis in axes):
            return 1
        if any(axis['missing_results'] or any(item['status'] != 'passed' for item in axis['results'].values())
               for axis in axes):
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
