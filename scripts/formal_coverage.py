# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Aggregate reviewed formal coverage mappings, independently of verifier outcomes."""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path


LEVELS = ('direct', 'partial', 'none', 'unclassified')
STATUSES = ('passed', 'failed', 'not_run')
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


def inventory(data):
    fields(data, {'revision', 'rules'}, set(), '목록')
    text(data['revision'], 'revision')
    rows = {'rules': {}, 'boundaries': {}}

    def collect(items, parent=None):
        group = 'rules' if parent is None else 'boundaries'
        if not isinstance(items, list):
            raise ValueError(f'{parent or group}: {group}는 배열이어야 합니다')
        for index, item in enumerate(items):
            where = f'{parent or group}[{index}]'
            required = {'id', 'description', 'coverage'}
            optional = {'checks', 'note'}
            if parent is None:
                required.update(('source', 'basis'))
                optional.add('boundaries')
            fields(item, required, optional, where)
            for key in required:
                text(item[key], f'{where}.{key}')
            name = item['id']
            if '/' in name:
                raise ValueError(f'{where}: ID에는 /를 쓸 수 없습니다')
            key = name if parent is None else f'{parent}/{name}'
            if key in rows[group]:
                raise ValueError(f'중복 ID: {key}')
            level = item['coverage']
            if level not in LEVELS:
                raise ValueError(f'{key}: coverage는 {LEVELS} 중 하나여야 합니다')
            if level != 'direct' or 'note' in item:
                text(item.get('note'), f'{key}.note')
            checks = item.get('checks', [])
            if not isinstance(checks, list) or bool(checks) != (level in ('direct', 'partial')):
                raise ValueError(f'{key}: 직접·부분 대응에만 비어 있지 않은 checks 배열이 필요합니다')
            for check in checks:
                text(check, f'{key}.checks')
            if len(checks) != len(set(checks)):
                raise ValueError(f'{key}: 중복 검사 ID')
            row = {k: v for k, v in item.items() if k not in ('boundaries', 'checks')}
            if checks:
                row['checks'] = sorted(checks)
            rows[group][key] = row
            if parent is None:
                collect(item.get('boundaries', []), key)

    collect(data['rules'])
    return rows


def outcomes(data, revision, checks):
    if data is None:
        return {}
    fields(data, {'revision', 'results'}, set(), '실행 결과')
    if data['revision'] != revision:
        raise ValueError('규칙 목록과 실행 결과의 revision이 다릅니다')
    results = data['results']
    if not isinstance(results, dict):
        raise ValueError('results는 검사 ID별 객체여야 합니다')
    for key, result in results.items():
        if key not in checks:
            raise ValueError(f'목록에 없는 검사: {key}')
        fields(result, {'status', 'evidence'}, set(), key)
        if result['status'] not in STATUSES:
            raise ValueError(f'{key}: status는 {STATUSES} 중 하나여야 합니다')
        text(result['evidence'], f'{key}.evidence')
    return results


def summarize(rows):
    coverage = Counter(row['coverage'] for row in rows.values())
    status = Counter(row['status'] for row in rows.values())
    return {
        'total': len(rows),
        'direct_percent': round(100 * coverage['direct'] / len(rows), 2) if rows else None,
        'coverage': {level: coverage[level] for level in LEVELS},
        'status': {state: status[state] for state in (*STATUSES, 'unmapped')},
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


def report(data, results=None, baseline=None):
    groups = inventory(data)
    checks = {check for rows in groups.values() for row in rows.values() for check in row.get('checks', [])}
    evidence = outcomes(results, data['revision'], checks)
    missing = sorted(checks - evidence.keys())
    for rows in groups.values():
        for row in rows.values():
            states = {evidence.get(key, {}).get('status', 'not_run') for key in row.get('checks', [])}
            if 'failed' in states:
                row['status'] = 'failed'
            elif 'not_run' in states:
                row['status'] = 'not_run'
            else:
                row['status'] = 'passed' if states else 'unmapped'
    result = {'revision': data['revision'], 'summary': {k: summarize(v) for k, v in groups.items()},
              'missing_results': missing, 'results': evidence, **groups}
    if baseline is not None:
        old = inventory(baseline)
        result['comparison'] = {'revision': baseline['revision'],
                                **{k: compare(old[k], rows) for k, rows in groups.items()}}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inventory', type=Path, nargs='?', help='규칙 목록 (기본: formal-coverage.json)')
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument('--results', type=Path, help='이번 실행 결과 JSON (지정하면 필수)')
    sources.add_argument('--current', action='store_true', help='현재 입력과 일치하는 스킬별 실행 근거만 반영')
    parser.add_argument('--check', action='store_true', help='파일을 쓰지 않고 기존 보고서와 대조')
    parser.add_argument('--baseline', type=Path, help='비교할 이전 규칙 목록 JSON')
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument('--strict', action='store_true', help='검사 0건, 실패 또는 미실행이면 종료 코드 1')
    args = parser.parse_args(argv)
    results = args.results
    if args.strict and not (results or args.current):
        parser.error('--strict에는 --results 또는 --current가 필요합니다')
    if args.current and args.inventory:
        parser.error('--current는 작업 트리의 formal-coverage.json에만 쓸 수 있습니다')
    try:
        inputs = (args.inventory or Path('formal-coverage.json'), results, args.baseline)
        if any(path and path.resolve() == args.output.resolve() for path in inputs):
            raise ValueError('입력 파일을 보고서로 덮어쓸 수 없습니다')
        data, run, previous = (read(path) if path else None for path in inputs)
        if (results and run is None) or (args.baseline and previous is None):
            raise ValueError('실행 결과와 비교 목록은 null일 수 없습니다')
        if args.current:
            sys.dont_write_bytecode = True
            from formal import current_results
            inventory(data)
            run = current_results(data['revision'])
        result = report(data, run, previous)
        if args.check:
            if not args.output.is_file() or read(args.output) != result:
                print(f'formal-coverage: 보고서 누락 또는 불일치: {args.output}', file=sys.stderr)
                return 1
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    except (OSError, ValueError) as error:
        print(f'formal-coverage: {error}', file=sys.stderr)
        return 2
    print(f"formal-coverage: {result['revision']} → {args.output}")
    for group, title in [('rules', '규칙'), ('boundaries', '경계조건')]:
        summary = result['summary'][group]
        rate = summary['direct_percent']
        label = '해당 없음' if rate is None else f'{rate:.2f}%'
        print(f"{title} {summary['total']}개, 직접 대응률 {label} | {summary['coverage']} | {summary['status']}")
        if 'comparison' in result:
            delta = result['comparison'][group]
            print(f"  추가 {len(delta['added'])}, 삭제 {len(delta['removed'])}, 변경 {len(delta['changed'])}")
    if args.strict and (not result['results'] or result['missing_results'] or
                        any(item['status'] != 'passed' for item in result['results'].values())):
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
