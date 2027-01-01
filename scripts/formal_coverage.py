# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1", "markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Aggregate reviewed formal coverage mappings, independently of verifier outcomes."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

if __name__ == '__main__':
    sys.dont_write_bytecode = True

if __package__:
    from .formal_contract import (LEVELS, STATUSES, catalog, checks_passed, fields, normal_passed,
                                  read, read_inventory,
                                  text, unique_ids, unique_keys, validate_batch_id, validate_evidence,
                                  validate_scenario_run, validate_selection, validate_workload)
    from .formal_mutations import execution_header, summarize as mutation_summary
else:
    from formal_contract import (LEVELS, STATUSES, catalog, checks_passed, fields, normal_passed,
                                 read, read_inventory,
                                 text, unique_ids, unique_keys, validate_batch_id, validate_evidence,
                                 validate_scenario_run, validate_selection, validate_workload)
    from formal_mutations import execution_header, summarize as mutation_summary


DEFAULT_OUTPUT = Path('.work/reports/formal-coverage/summary.json')


def adopted_scenarios(root):
    """Use the same spec files, local IDs and partial adoption rules as docs-check."""
    specs = root / 'docs/specs'
    if not specs.is_dir():
        return {}
    from docs_check import collect_traces, is_project_doc, parse, project_files

    def invalid(path, line, message):
        raise ValueError(f'{path.relative_to(root).as_posix()}:{line}: {message}')

    # docs_check caches tokens by path, but a new report may follow a spec edit.
    parse.cache_clear()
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


def merge_results(parts, revision, inventory_hash, *, required_properties):
    """None permits partial reports. Completion uses the checkout's check → group mapping."""
    merged = {'revision': revision, 'results': {}, 'properties': {}}
    complete = required_properties is not None
    required_groups = sorted(set(required_properties.values())) if complete else None
    for part in parts:
        fields(part, {'revision', 'inventory_hash', 'results'}, {'properties', 'selection', 'metrics', 'ci'}, '실행 결과')
        if part['inventory_hash'] != inventory_hash:
            raise ValueError('실행 결과와 규칙 목록의 inventory_hash가 다릅니다')
        validate_selection(part, required_groups=required_groups)
        if part['revision'] != revision:
            raise ValueError('규칙 목록과 실행 결과의 revision이 다릅니다')
        for axis in ('results', 'properties'):
            values = part.get(axis, {})
            if not isinstance(values, dict):
                raise ValueError(f'{axis}: 검사 ID별 객체가 필요합니다')
            if complete and axis == 'properties' and values and values.keys() != required_properties.keys():
                raise ValueError('전체 기본 구현 검사를 한 원본에 모두 제출해야 합니다')
            if overlap := values.keys() & merged[axis].keys():
                raise ValueError(f'중복 검사 결과: {sorted(overlap)}')
            merged[axis].update(values)
    return merged


def read_receipts(paths, expected, inventory_hash):
    if expected is None:
        return [read(path) for path in paths]
    from formal_workspace import ci_identity
    fields(expected, {'revision', 'inventory_hash', 'checks', 'result_hashes', 'ci'},
           {'mutations_hash', 'mutation_run', 'scenario_hash', 'scenario_run', 'properties_batch'}, '기대 실행')
    ci = ci_identity()
    if not ci or expected['ci'] != ci:
        raise ValueError('기대 실행의 ci가 대상 커밋 또는 FORMAL_CI_JOB_ID와 다릅니다')
    if expected['inventory_hash'] != inventory_hash:
        raise ValueError('기대 실행과 규칙 목록의 inventory_hash가 다릅니다')
    hashes = expected['result_hashes']
    if not isinstance(hashes, list) or len(hashes) != len(paths) or not all(
            isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) for value in hashes):
        raise ValueError('result_hashes: --results 순서대로 원본 파일별 SHA-256 지문이 필요합니다')
    # Parse exactly the bytes checked against the independent CI record, before merging.
    parts = []
    for path, value in zip(paths, hashes, strict=True):
        part = read(path, expected_hash=value)
        if not isinstance(part, dict) or part.get('ci') != ci:
            raise ValueError(f'{path}: 대상 커밋 또는 CI 작업 불일치')
        parts.append(part)
    return parts


def read_supplement(path, expected, hash_key, run_key):
    """CI pins both the producer invocation and the exact bytes it returned.

    Also return the digest of the very bytes parsed, so a completion never has to read the source again.
    """
    if path is None:
        if expected is not None and expected.keys() & {hash_key, run_key}:
            raise ValueError(f'{run_key}: 기대 실행에 등록된 결과가 누락되었습니다')
        return None, None
    checksum = text(expected.get(hash_key), hash_key) if expected is not None else None
    data, digest = read_inventory(path)
    if checksum is not None and digest != checksum:
        raise ValueError(f'{path}: 실행 결과 원본 지문 불일치')
    if not isinstance(data, dict):
        raise ValueError(f'{path}: 결과 객체가 필요합니다')
    if expected is not None:
        if data.pop('ci', None) != expected['ci']:
            raise ValueError(f'{path}: 대상 커밋 또는 CI 작업 불일치')
        if data.get('run_id') != text(expected.get(run_key), run_key):
            raise ValueError(f'{path}: 기대한 {run_key}과 결과의 run_id가 다릅니다')
    return data, digest


def file_identity(path):
    """Spelling, links and letter case can name one file, so compare the file itself."""
    try:
        info = Path(path).stat()
    except (OSError, ValueError):
        return None
    return info.st_dev, info.st_ino


def _verify_log(key, record, root, header=None):
    path = Path(record['evidence'])
    if path.anchor or not path.resolve().is_relative_to(root) or not path.is_file():
        raise ValueError(f'{key}: 저장소 안의 실행 로그가 필요합니다')
    with path.open('rb') as stream:
        info = os.fstat(stream.fileno())
        if not info.st_size:
            raise ValueError(f'{key}: 실행 로그가 비어 있습니다')
        # Hash the very same header and body we inspect, without loading a model trace into memory.
        line = stream.readline(8193) if header is not None else b''
        if hashlib.file_digest(stream, lambda: hashlib.sha256(line)).hexdigest() != record['log_hash']:
            raise ValueError(f'{key}: 실행 로그 지문 불일치')
        if header is not None:
            if len(line) > 8192 or not line.endswith(b'\n') or len(line) == info.st_size:
                raise ValueError(f'{key}: 실행 로그에 식별 행과 원본 출력이 필요합니다')
            identity = json.loads(line.decode('utf-8'), object_pairs_hook=unique_keys)
            if identity != header or type(identity['round']) is not int:
                raise ValueError(f"{key} {header['round']}회차: 로그의 실행 정보가 변형 결과와 다릅니다")
        return info.st_dev, info.st_ino


def verify_evidence_files(result, mutations, output):
    """Ordinary tests may share a suite log. Each protected mutation needs a distinct log."""
    normal = [item['evidence'] for axis in (result, result['properties']) for item in axis['results'].values()]
    rounds = [mutations['mutations'], *mutations.get('repeats', [])] if mutations is not None else []
    # A not_run record carries a reason instead of a log, and stays unmet without any file access.
    observed = [(number, key, row) for number, records in enumerate(rounds, 1) for key, record in records.items()
                for row in (record, record.get('unit')) if row and row['status'] != 'not_run']
    root = Path.cwd().resolve()
    protected = set(result['protection'].get('scenarios', ()))
    verified = {}
    for name, test in (result['test_results'] or {}).items():
        if test['status'] == 'not_run':
            continue
        path = test['evidence']
        normal.append(path)
        if protected.isdisjoint(test['scenarios']):
            continue
        if path not in verified:
            _verify_log(name, test, root)
            verified[path] = test['log_hash']
        elif verified[path] != test['log_hash']:
            raise ValueError(f'{name}: 공유 실행 로그 지문 불일치')
    if (target := file_identity(output)) is not None:
        mutant = [record['evidence'] for _, _, record in observed]
        if any(file_identity(path) == target for path in (*normal, *mutant)):
            raise ValueError('실행 근거 파일을 보고서로 덮어쓸 수 없습니다')
    checked = set(result['protection']['mutations'])
    checked.update(key for key, item in result.get('mutations', {}).get('items', {}).items() if 'unit_check' in item)
    checked.update(key for _, key, row in observed if 'execution_id' in row)
    if not checked or not observed:
        return

    others = normal + [record['evidence'] for _, key, record in observed if key not in checked]
    taken = {file_identity(path) for path in others}
    for number, key, record in observed:
        if key not in checked:
            continue
        if 'log_hash' not in record:
            raise ValueError(f'{key}: 결함의 실행 기록에는 log_hash가 필요합니다')
        header = None
        if 'execution_id' in record:
            header = execution_header(mutations['run_id'], record['execution_id'], key, number,
                                      record['check'], record['mutant_hash'], record.get('failure'),
                                      record.get('failed_id'))
        identity = _verify_log(key, record, root, header)
        if identity in taken:
            raise ValueError(f'{key}.evidence: 정상 검사나 다른 변형의 기록과 같은 파일입니다')
        taken.add(identity)


def verify_receipts(run, expected, inventory_hash, *, complete):
    """Local receipts have a current original. Remote receipts need an independent CI record."""
    checks = run['results'].keys() | run['properties'].keys()
    if expected is not None and (complete or 'properties_batch' in expected):
        validate_batch_id(run['properties'], expected.get('properties_batch'))
    if expected is None:
        if not checks:
            return
        from formal import current_results
        current = current_results(run['revision'], inventory_hash, explicit=True, complete=complete)
        for axis in ('results', 'properties'):
            for check, item in run[axis].items():
                if item != current[axis].get(check):
                    raise ValueError(f'{check}: 현재 입력과 마지막 실행 원본에 일치하는 결과가 아닙니다')
        return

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
            _verify_log(check, {'evidence': item['evidence'], 'log_hash': record['log_hash']}, root)


def outcomes(data, revision, checks, axis, contracts):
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
        validate_evidence(result, key, revision, axis, contracts[key])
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


def _kind_summary(rows, policy, current):
    """A mixed link does not prove that either kind covers the rule on its own."""
    by_kind, combinations = {}, {}
    for row in rows.values():
        kinds = {}
        for check in row.get('checks', ()):
            kinds.setdefault(policy[check]['kind'], set()).add(current.get(check, 'not_run'))
        if not kinds:
            continue
        group = combinations.setdefault('+'.join(sorted(kinds)), Counter())
        group[row['coverage']] += 1
        for kind, states in kinds.items():
            counts = by_kind.setdefault(kind, Counter())
            counts['linked'] += 1
            counts[verdict(states)] += 1
    return {'by_kind': by_kind, 'combinations': combinations}


def axis_report(data, results, baseline, scope, groups, checks, contracts):
    implementation = scope == 'properties'
    evidence = outcomes(results, data['revision'], checks, 'properties' if implementation else 'results', contracts)
    # Keep historical evidence visible without counting an unselected pass as a fresh verdict.
    current = {key: item['status'] for key, item in evidence.items()
               if item['run']['origin'] != 'previous' or item['status'] == 'failed'}
    missing = sorted(checks - current.keys())
    for rows in groups.values():
        for row in rows.values():
            states = {current.get(key, 'not_run') for key in row.get('checks', [])}
            row['status'] = 'not_applicable' if row['coverage'] == 'not_applicable' else verdict(states)
    summary = {group: summarize(rows) | _kind_summary(rows, data['check_policy'], current)
               for group, rows in groups.items()}
    result = {'revision': data['revision'], 'summary': summary,
              'missing_results': missing, 'results': evidence, **groups}
    if baseline is not None:
        old = baseline[scope]
        result['comparison'] = {'revision': baseline['revision'],
                                **{k: compare(old[k], rows) for k, rows in groups.items()}}
    return result


def _generated_trace(links, results):
    """Count each command's measured cases once, not once per rule, method or scenario."""
    scenarios, rules, boundaries = set(), set(), set()
    measured = unlinked = 0
    unknown = []
    for check, entry in links.items():
        entry['scenarios'] = sorted(entry['scenarios'])
        scenarios.update(entry['scenarios'])
        rules.update(entry['rules'])
        boundaries.update(entry['boundaries'])
        result = results.get(check, {})
        run = result.get('run', {})
        status = result.get('status', 'not_run')
        current = run.get('origin') == 'executed' and status != 'not_run'
        cases = run.get('workload', {}).get('cases') if current else None
        entry.update(status=status if current else 'not_run', origin=run.get('origin'), cases=cases)
        if cases is None:
            unknown.append(check)
        else:
            measured += cases
            if not entry['scenarios']:
                unlinked += cases
    return {'checks': links, 'rules': sorted(rules), 'boundaries': sorted(boundaries), 'scenarios': sorted(scenarios),
            'measured_cases': measured, 'unlinked_cases': unlinked, 'unmeasured_checks': sorted(unknown)}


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
    implementation = axes['properties']
    generated = {key: {'rules': [], 'boundaries': [], 'scenarios': set()}
                 for key, policy in data['check_policy'].items() if policy['kind'] == 'generated'}
    for group in ('rules', 'boundaries'):
        for key, row in design[group].items():
            tags = row.get('scenarios')
            if tags is None:
                tags = design['rules'][key.split('/')[0]]['scenarios']
            for check in implementation[group][key].get('checks', ()):
                if check in generated:
                    generated[check][group].append(key)
                    generated[check]['scenarios'].update(tags)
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

    implementation['generated_trace'] = _generated_trace(generated, implementation['results'])
    if tests is not None:
        fields(tests, {'revision', 'tests'}, {'run_id'}, '일반 테스트')
        if 'run_id' in tests:
            text(tests['run_id'], 'run_id')
        if tests['revision'] != data['revision'] or not isinstance(tests['tests'], dict):
            raise ValueError('일반 테스트에는 목록과 같은 revision과 테스트 ID별 tests 객체가 필요합니다')
        protected = set(data.get('protection', {}).get('scenarios', ()))
        for name, test in tests['tests'].items():
            text(name, '테스트 ID')
            fields(test, {'scenarios', 'status', 'evidence'}, {'log_hash'}, name)
            tags = unique_ids(test['scenarios'], f'{name}.scenarios')
            if not tags or test['status'] not in STATUSES:
                raise ValueError(f'{name}: 연결한 시나리오와 유효한 테스트 결과가 필요합니다')
            text(test['evidence'], f'{name}.evidence')
            executed = test['status'] != 'not_run' and not protected.isdisjoint(tags)
            if executed and 'run_id' not in tests:
                raise ValueError(f'{name}: 보호 시나리오의 run_id가 필요합니다')
            if executed or 'log_hash' in test:
                digest = text(test.get('log_hash'), f'{name}.log_hash')
                if test['status'] == 'not_run' or not re.fullmatch('[0-9a-f]{64}', digest):
                    raise ValueError(f'{name}.log_hash: 실행한 시험의 소문자 SHA-256이 필요합니다')
            for tag in tags:
                scenario(tag, name)['tests'][name] = test['status']
    execution = {'design': Counter(), 'properties': Counter(), 'tests': Counter(), 'linked_without_checks': []}
    completeness = {axis: Counter() for axis in axes}
    for tag, entry in scenarios.items():
        entry['test_status'] = verdict(entry['tests'].values()) if tests is not None else 'not_reported'
        execution['tests'][entry['test_status']] += 1
        entry['verification'] = {}
        for axis in axes:
            applicable = [row[axis] for row in entry['rules'].values() if row[axis]['coverage'] != 'not_applicable']
            linked = [row['status'] for row in applicable if row.get('checks')]
            state = verdict(linked)
            if not applicable and entry['review'] != 'unreviewed':
                level = state = 'not_applicable'
            elif not linked:
                level = 'no_checks'
            elif len(linked) < len(applicable):
                level = 'has_unmapped'
            elif any(row['coverage'] == 'partial' for row in applicable):
                level = 'has_partial'
            else:
                level = 'all_direct'
            completeness[axis][level] += 1
            entry['verification'][axis] = {'completeness': level, 'mapped_status': state,
                                           'mapped_rows': len(linked), 'unmapped_rows': len(applicable) - len(linked)}
            execution[axis][state] += 1
        if entry['review'] == 'linked' and not any(v['mapped_rows'] for v in entry['verification'].values()):
            execution['linked_without_checks'].append(tag)

    counts = Counter(entry['review'] for entry in scenarios.values())
    total = len(scenarios)
    summary = {'total': total, 'linked': counts['linked'], 'not_applicable': counts['not_applicable'],
               'unreviewed': counts['unreviewed'],
               'reviewed_percent': round(100 * (total - counts['unreviewed']) / total, 2) if total else None}
    return {'scenario_summary': summary, 'scenario_execution': execution,
            'scenario_completeness': completeness, 'scenarios': scenarios,
            'test_results': tests['tests'] if tests is not None else None,
            'scenario_run': tests.get('run_id') if tests is not None else None}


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


def _measurements(kind, before, after):
    if kind == 'model':
        for name in ('states', 'depth'):
            yield name, before.get(name), after.get(name)
        yield from _bucket_measurements('state_hits', before.get('state_hits', {}), after.get('state_hits', {}))
    else:
        yield 'max_sequence', before.get('max_sequence'), after.get('max_sequence')
        for name in ('test_cases', 'class_hits'):
            yield from _bucket_measurements(name, before.get(name, {}), after.get(name, {}))
        old, new = before.get('test_class_hits', {}), after.get('test_class_hits', {})
        for test in sorted(old.keys() | new.keys()):
            yield from _bucket_measurements(f'test_class_hits.{test}', old.get(test, {}), new.get(test, {}))


def _bucket_measurements(prefix, before, after):
    for name in sorted(before.keys() | after.keys()):
        yield f'{prefix}.{name}', before.get(name), after.get(name)


def compare_exploration(previous, current):
    """Compare successful measurements, not configured limits or method counts."""
    warnings, skipped = [], []
    policies = previous.get('check_policy', {})
    for kind in ('model', 'generated'):
        source = previous if kind == 'model' else previous.get('properties', {})
        results = source.get('results', {}) if isinstance(source, dict) else None
        if not isinstance(policies, dict) or not isinstance(results, dict):
            raise ValueError('이전 보고서의 검사 정책 또는 결과가 올바르지 않습니다')
        axis = current if kind == 'model' else current['properties']
        for check, item in axis['results'].items():
            if current['check_policy'][check]['kind'] != kind or check not in results:
                continue
            policy = policies.get(check, {})
            if not isinstance(policy, dict):
                raise ValueError(f'{check}: 이전 보고서의 검사 종류가 올바르지 않습니다')
            if policy.get('kind') != kind or item['status'] != 'passed' or item['run']['origin'] == 'previous':
                continue
            old = results[check]
            if not isinstance(old, dict) or not isinstance(old.get('run'), dict):
                raise ValueError(f'{check}: 이전 보고서의 실행 근거가 없습니다')
            if old.get('status') != 'passed' or old['run'].get('origin') not in ('executed', 'reused'):
                continue
            # Older reports could omit workload. Never relax validation of the current receipt.
            measured = validate_workload(old['run']['workload'], check) if 'workload' in old['run'] else {}
            for metric, before, after in _measurements(kind, measured, item['run']['workload']):
                if before is None or after is None:
                    if before != after:
                        skipped.append({'check': check, 'metric': metric,
                                        'missing': 'previous' if before is None else 'current'})
                elif before and after * 2 <= before:
                    warnings.append({'check': check, 'metric': metric, 'before': before, 'after': after})
    return {'exploration_warnings': warnings, 'exploration_skipped': skipped}


def report(data, results=None, baseline=None, *, adopted, tests=None, previous_report=None, mutations=None):
    return _report(data, catalog(data), results, baseline, adopted, tests, previous_report, mutations)


def _report(data, prepared, results, baseline, adopted, tests, previous_report, mutations):
    groups, checks, contracts = prepared
    prior = None
    if baseline is not None:
        prior = catalog(baseline)[0]
        prior['revision'] = baseline['revision']
    design = axis_report(data, results, prior, 'formal', groups['formal'], checks['formal'], contracts)
    properties = axis_report(data, results, prior, 'properties', groups['properties'], checks['properties'], contracts)
    design['check_policy'] = data['check_policy']
    design['minimums'] = data.get('minimums', {})
    protection = data.get('protection', {'rules': [], 'scenarios': []})
    scenarios = unique_ids(protection['scenarios'], 'protection.scenarios')
    design.update(scenario_report(data, {'design': design, 'properties': properties}, adopted, tests))
    if missing := set(scenarios) - design['scenarios'].keys():
        raise ValueError(f'protection.scenarios: 현재 목록에 없는 보호 대상: {sorted(missing)}')
    protected = unique_ids(protection.get('mutations', []), 'protection.mutations')
    design['protection'] = {'rules': sorted(protection['rules']), 'scenarios': scenarios, 'mutations': protected}
    for section in ('rule_reviews', 'scenario_reviews'):
        if section in data:
            design[section] = data[section]
    design['properties'] = properties
    if previous_report is not None:
        design['scenario_changes'] = scenario_changes(previous_report, design['scenarios'])
        design.update(compare_exploration(previous_report, design))
    if 'mutations' in data or mutations is not None or protected:
        design['mutations'] = mutation_summary(data.get('mutations', {}), mutations, design)
        if mutations is not None and 'run_id' in mutations:
            design['mutation_run'] = mutations['run_id']
    return design


def print_summary(result, axis):
    for group, title in [('rules', '규칙'), ('boundaries', '경계조건')]:
        summary = result['summary'][group]
        rate = summary['direct_percent']
        label = '해당 없음' if rate is None else f'{rate:.2f}%'
        print(f"{axis} {title} {summary['total']}개, 직접 대응률 {label} | {summary['coverage']} | {summary['status']}")
        for kinds, counts in sorted(summary['combinations'].items()):
            print(f"  {kinds} 연결: 직접 {counts['direct']}개 · 부분 {counts['partial']}개")
        if 'comparison' in result:
            delta = result['comparison'][group]
            print(f"  추가 {len(delta['added'])}, 삭제 {len(delta['removed'])}, 변경 {len(delta['changed'])}")


    if trace := result.get('generated_trace'):
        linked = len(trace['scenarios'])
        print(f"생성 검사 {len(trace['checks'])}개: 규칙 {len(trace['rules'])}개 · 경계조건 {len(trace['boundaries'])}개 · "
              f"채택 시나리오 {linked}개 연결 | 측정한 판정 {trace['measured_cases']}건 중 "
              f"시나리오 연결 없는 명령 {trace['unlinked_cases']}건 · 판정 수 미확인 검사 {len(trace['unmeasured_checks'])}개")


def print_cost(title, row):
    per = row['ns_per_detection']
    cost = f'{per / 1e6:g} ms' if per is not None else '산출 불가'
    print(f"{title}: 총 {row['duration_ns'] / 1e6:g} ms, 검출 {row['detected']}개, "
          f"건당 {cost}, 공통 예산 내 검출 {row['within_budget']:g}개")


def print_costs(costs):
    """Print the comparison, followed by every round of a repeated measurement."""
    rounds = costs.get('rounds', [])
    sides = [('unit', '단위'), ('generated', '속성')]
    if costs['incomplete']:
        print(f"검출 비용 비교 불가: {', '.join(costs['incomplete'])}")
        for number, sample in enumerate(rounds, 1):
            if sample['incomplete']:
                print(f"  {number}회차 판정 누락: {', '.join(sample['incomplete'])}")
        if costs.get('mixed'):
            print(f"  회차 간 결과 불일치: {', '.join(costs['mixed'])}")
        return
    repeated = f'{len(rounds)}회 중앙값 · ' if rounds else ''
    print(f"같은 결함 {costs['total']}개 · {repeated}공통 예산 {costs['budget_ns'] / 1e6:g} ms "
          f"· 단위만 {len(costs['unit_only'])}개 · 속성만 {len(costs['generated_only'])}개")
    for name, label in sides:
        print_cost(f'  {label}', costs[name])
    for number, sample in enumerate(rounds, 1):
        first = '단위' if sample['order'] == 'unit_first' else '속성'
        for name, label in sides:
            print_cost(f'  {number}회차({first} 먼저) {label}', sample[name])


def _guard_history(root):
    """Only verified completion submissions saved at the guard decision, never a count of product bugs."""
    entries, seen = [], set()
    for path in sorted(root.rglob('guard-blocks/*.json')):
        digest = path.stem
        if not re.fullmatch('[0-9a-f]{64}', digest):
            raise ValueError(f'{path}: 보호 차단 보고서 지문이 없습니다')
        report = read(path, expected_hash=digest)
        if digest in seen:
            continue
        seen.add(digest)
        if (not isinstance(report, dict) or not re.fullmatch('[0-9a-f]{64}', str(report.get('guard_hash')))
                or not report.get('regressions') or not report.get('protection_effect', {}).get('blocked_only_by_guard')
                or not normal_passed(report)):
            raise ValueError(f'{path}: 정상 검사를 통과한 보호 기준 단독 차단 근거가 아닙니다')
        entries.append({'report': path.as_posix(), 'revision': report['revision'], 'ci': report.get('ci'),
                        'inventory_hash': report['inventory_hash'], 'guard_hash': report['guard_hash'],
                        'regressions': report['regressions']})
    if not entries:
        raise ValueError(f'{root}: 보존한 보호 기준 단독 차단 보고서가 없습니다')
    return {'blocked_submissions': len(entries), 'reports': entries}


def main(argv=None, *, attempt=None, producer_hashes=None):
    """`producer_hashes` collects the digests of the submitted --scenario-results and --mutations bytes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guard-history', type=Path, help='폴더 아래 보관한 guard-blocks의 단독 차단 사례만 조회')
    parser.add_argument('inventory', type=Path, nargs='?', help='규칙 목록 (기본: formal-coverage.json)')
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument('--results', type=Path, action='append', help='이번 실행 결과 JSON (여러 파일은 옵션 반복)')
    sources.add_argument('--current', action='store_true', help='현재 입력과 일치하는 검사 묶음별 실행 근거만 반영')
    parser.add_argument('--expected-runs', type=Path,
                        help='외부 CI의 규칙 목록·결과·시나리오·변형 원본 지문과 검사별 실행 ID·입력·로그 지문')
    parser.add_argument('--complete', action='store_true',
                        help='필수 실행 결과와 시나리오 검토를 확인하고 보호 대상이 있으면 기준 보고서를 요구')
    parser.add_argument('--check', action='store_true', help='파일을 쓰지 않고 기존 보고서와 대조')
    parser.add_argument('--baseline', type=Path, help='비교할 이전 규칙 목록 JSON')
    parser.add_argument('--scenario-baseline', type=Path, help='시나리오 변경을 대조할 이전 집계 보고서')
    parser.add_argument('--guard', type=Path, help='보호 범위를 대조하고 --scenario-baseline이 없으면 시나리오·탐색 변경도 비교')
    parser.add_argument('--mutations', type=Path, help='격리한 결함 주입 결과를 정상 검사와 별도로 집계')
    parser.add_argument('--scenario-results', type=Path, help='시나리오 태그가 있는 일반 테스트 결과')
    parser.add_argument('--require-reviewed', action='store_true', help='미검토 시나리오가 있으면 종료 코드 1')
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument('--strict', action='store_true', help='검사 0건, 실패·미실행 또는 필수 결함 미검출이면 종료 코드 1')
    args = parser.parse_args(argv)
    if args.guard_history:
        if any(value != parser.get_default(name) for name, value in vars(args).items() if name != 'guard_history'):
            parser.error('--guard-history는 보관한 차단 사례만 조회합니다')
        try:
            print(json.dumps(_guard_history(args.guard_history), ensure_ascii=False, indent=2))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            print(f'formal-coverage: --guard-history: {error}', file=sys.stderr)
            return 2
        return 0
    results = args.results
    if args.complete:
        if args.current or args.inventory:
            parser.error('--complete는 기본 규칙 목록과 이번 실행 원본을 사용합니다')
        args.strict = args.require_reviewed = True
    if (args.strict or args.guard) and not (results or args.current or args.complete):
        parser.error('--strict와 --guard에는 --results 또는 --current가 필요합니다')
    if args.current and args.inventory:
        parser.error('--current는 작업 트리의 formal-coverage.json에만 쓸 수 있습니다')
    if args.expected_runs and not results:
        parser.error('--expected-runs에는 --results가 필요합니다')
    try:
        source = args.inventory or Path('formal-coverage.json')
        data, inventory_hash = read_inventory(source)
        prepared = catalog(data)
        required_properties = None
        guard_hash = None
        if args.complete:
            from formal_guard import completion_pin
            _, required, _ = prepared
            guard_hash = completion_pin(data.get('protection', {}), args.guard)
            if not results:
                from formal import OUTPUT
                results = [OUTPUT / f'{scope}.json' for scope, checks in required.items() if checks]
            required_properties = {}
            if required['properties']:
                from formal import property_owners
                required_properties = property_owners(required['properties'])
        inputs = (args.baseline, args.scenario_baseline, args.guard, args.expected_runs)
        sources_to_keep = (source, *inputs, args.scenario_results, args.mutations, *(results or []))
        output_id = file_identity(args.output)
        if output_id and any(path and file_identity(path) == output_id for path in sources_to_keep):
            raise ValueError('입력 파일을 보고서로 덮어쓸 수 없습니다')
        values = [read(path, expected_hash=guard_hash if path == args.guard else None) if path else None
                  for path in inputs]
        if any(path and value is None for path, value in zip(inputs, values)):
            raise ValueError('입력 파일은 null일 수 없습니다')
        previous, previous_report, guard, expected = values
        if previous_report is None:
            previous_report = guard
        parts = read_receipts(results or [], expected, inventory_hash)
        tests, tests_hash = read_supplement(args.scenario_results, expected, 'scenario_hash', 'scenario_run')
        mutations, mutations_hash = read_supplement(args.mutations, expected, 'mutations_hash', 'mutation_run')
        if producer_hashes is not None:
            producer_hashes.update({name: digest for name, digest in
                                    (('scenarios', tests_hash), ('mutations', mutations_hash)) if digest})
        if args.complete and expected is None and mutations is not None:
            run_id = attempt or os.environ.get('FORMAL_MUTATION_RUN')
            if not run_id or mutations.get('run_id') != run_id:
                raise ValueError('결함 주입 결과의 run_id가 이번 FORMAL_MUTATION_RUN과 일치해야 합니다')
        adopted = adopted_scenarios(Path.cwd())
        run = None
        if args.current or parts:
            if args.current:
                from formal import current_results
                run = current_results(data['revision'], inventory_hash)
            else:
                run = merge_results(parts, data['revision'], inventory_hash, required_properties=required_properties)
        result = _report(data, prepared, run, previous, adopted, tests, previous_report, mutations)
        result['inventory_hash'] = inventory_hash
        if expected is not None:
            result['ci'] = expected['ci']
        if guard_hash:
            result['guard_hash'] = guard_hash
        if args.complete and expected is None and tests is not None:
            validate_scenario_run(result, attempt or os.environ.get('FORMAL_SCENARIO_RUN'))
        if parts:
            verify_receipts(run, expected, inventory_hash, complete=bool(required_properties))
        verify_evidence_files(result, mutations, args.output)
        passed = args.strict and guard is None and checks_passed(result)
        if guard is not None:
            from formal_guard import regressions
            result['regressions'] = regressions(guard, result)
            # Compare the same submitted evidence. Never simulate a successful unprotected product run.
            passed = normal = normal_passed(result)
            result['protection_effect'] = {
                'normal_checks_passed': normal,
                'blocked_only_by_guard': normal and bool(result['regressions']),
            }
        blocked = guard_hash and result['protection_effect']['blocked_only_by_guard']
        if blocked and expected is None and parts and parts[0].get('ci'):
            result['ci'] = parts[0]['ci']
        if args.check:
            if not args.output.is_file() or read(args.output) != result:
                print(f'formal-coverage: 보고서 누락 또는 불일치: {args.output}', file=sys.stderr)
                return 1
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            raw = (json.dumps(result, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
            args.output.write_bytes(raw)
            if blocked:
                # No completion.json is issued for this decision. Preserve the evidence before the next run.
                folder = DEFAULT_OUTPUT.parent / 'guard-blocks'
                folder.mkdir(parents=True, exist_ok=True)
                saved = folder / f'{hashlib.sha256(raw).hexdigest()}.json'
                if not saved.exists():
                    saved.write_bytes(raw)
                print(f'보호 기준 단독 차단 원본: {saved}', file=sys.stderr)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'formal-coverage: {error}', file=sys.stderr)
        return 2
    print(f"formal-coverage: {result['revision']} → {args.output}")
    print_summary(result, '설계')
    print_summary(result['properties'], '구현')
    counts = result['scenario_summary']
    print(f"채택 시나리오 {counts['total']}개: 연결 {counts['linked']}, 대상 외 {counts['not_applicable']}, "
          f"미검토 {counts['unreviewed']}")
    execution = result['scenario_execution']
    for axis, label in (('design', '설계'), ('properties', '구현')):
        levels = result['scenario_completeness'][axis]
        print(f"{label} 시나리오: 모두 직접 {levels['all_direct']} · 부분 포함 {levels['has_partial']} · "
              f"미연결 포함 {levels['has_unmapped']} · 검사 없음 {levels['no_checks']} · 대상 외 {levels['not_applicable']}")
    print(f"시나리오의 연결 검사 판정: 설계 {dict(execution['design'])} · 구현 {dict(execution['properties'])}")
    print(f"일반 시험 제출·판정: {dict(execution['tests'])} · 규칙만 연결 {len(execution['linked_without_checks'])}개")
    for tag, entry in result['scenarios'].items():
        if entry['review'] == 'unreviewed':
            print(f'  미검토: {tag}')
    for tag, delta in result.get('scenario_changes', {}).items():
        print(f"  {delta['change']} {tag}: 규칙 {delta['rules']}, 설계 {delta['design']}, 구현 {delta['properties']}")
    for check, candidate in result.get('review_candidates', {}).items():
        subject = '모델·명제' if candidate['axis'] == 'design' else '생성기·기대값'
        basis = '등록 파일' if candidate['basis'] == 'sources_hash' else '실행 입력 전체'
        print(f"보호 규칙 재검토 후보 {', '.join(candidate['rules'])}: {check} {subject} 확인 ({basis} 지문 변경)")
    for tag, change in result.get('scenario_review_changes', {}).items():
        print(f"보호 시나리오 재검토 {tag} ({change['status']}): {change['change_hash']} · 시험 {change['tests']}")
    for rule, change in result.get('review_changes', {}).items():
        print(f"보호 규칙 재검토 {rule} ({change['status']}): {change['change_hash']} · "
              f"설계 {change['design']}, 구현 {change['properties']}")
        if 'tests' in change:
            print(f"  함께 검토할 일반 시험: {change['tests']}")
        for check in change['inputs']:
            print(f"  필수 검토 입력 {check}: {result['check_policy'][check]['review_inputs']}")
    if tests is not None:
        print(f"일반 테스트: {dict(Counter(item['status'] for item in tests['tests'].values()))}")
    if 'mutations' in result:
        for axis, label in [('design', '설계'), ('properties', '구현')]:
            stats = result['mutations']['summary'][axis]
            rate = stats['detected_percent']
            percentage = '해당 없음' if rate is None else f'{rate:.2f}%'
            print(f"{label} 결함 주입 {stats['total']}개: 검출 {stats['detected']} ({percentage}), "
                  f"미검출 {stats['survived']}, 판정 불가 {stats['inconclusive']}, 미실행 {stats['not_run']}")
        if costs := result['mutations'].get('comparison'):
            print_costs(costs)
        if unmet := result['mutations'].get('unmet'):
            from formal_mutations import detection_problem
            for key in unmet:
                print(f"필수 결함 {key}: {detection_problem(result['mutations']['items'][key])}", file=sys.stderr)
    for skip in result.get('exploration_skipped', []):
        period = '이전' if skip['missing'] == 'previous' else '현재'
        print(f"탐색 비교 제외: {skip['check']} {skip['metric']} ({period} 보고서 미측정)")
    for alert in result.get('exploration_warnings', []):
        print(f"탐색 범위 급감: {alert['check']} {alert['metric']} {alert['before']} → {alert['after']}", file=sys.stderr)
    if result.get('regressions'):
        if result['protection_effect']['blocked_only_by_guard']:
            print('제출한 정상 검사와 시나리오 검토는 통과했지만 보호 기준에서 추가로 차단했습니다.', file=sys.stderr)
        for violation in result['regressions']:
            print(f'보호 기준 위반: {violation}', file=sys.stderr)
        return 1
    if args.require_reviewed and counts['unreviewed']:
        return 1
    if args.strict:
        if unmet := result.get('mutations', {}).get('unmet'):
            print(f'필수 결함 검출 누락: {", ".join(unmet)}', file=sys.stderr)
            return 1
        if not passed:
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
