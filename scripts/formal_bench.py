# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Measure input scans, fingerprint methods, dependencies and saved receipts without executing or changing
anything in the target. Only `--archive` writes: a new copy of a completion run into the named folder."""

import argparse
from collections import defaultdict
from contextlib import chdir
from datetime import datetime
from itertools import chain, groupby
import hashlib
import heapq
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns

sys.dont_write_bytecode = True
import formal
from formal_contract import (REQUIRED_STAT, STATUSES, all_passed, child_costs, fields, normal_passed,
                             runner_batch, text, unique_ids, validate_scenario_run, workload_ms,
                             workload_volume)


SERIES = ('full', 'unchanged', 'private', 'shared')
AXES = ('formal', 'properties')
PRODUCERS = ('scenarios', 'mutations')
# Command phases a check may measure itself. None is derived from another time.
PHASES = ('setup', 'generation', 'judge', 'build', 'wait')
# A full object name. A branch, tag or short name can move or turn ambiguous later.
PINNED = re.compile(r'[0-9a-fA-F]{40}|[0-9a-fA-F]{64}')
# Runner reasons for running a group again although no input changed. Other reasons list what changed.
RERUNS = {'유효한 결과 없음', '공통 입력 지문 누락 또는 손상', '검사 결과 누락', '실행 입력 지문 불일치',
          '검증 규칙 목록 버전 변경', '입력 관찰 불완전', '실행 근거 누락 또는 손상', '이전 검사 실패 또는 미실행'}
# Changes of the measuring setup rather than of the product.
SETUP = {'실행기', '환경', '도구'}
# Files whose bytes decide what a fingerprint measurement means.
MEASURED = ('formal.py', 'formal_workspace.py', 'formal_contract.py', 'formal_bench.py')
# Workload equality excludes timings, not the discarded inputs the generator actually had to produce.
STAGES = ('collect_ms', 'plan_ms', 'execute_ms', 'recheck_ms')


def scan(step, sample, serial=False):
    """List the work tree once and fingerprint it by `prefetch`, or by one access per path."""
    print(f'{step} 경로 열거 시작', file=sys.stderr, flush=True)
    start = perf_counter_ns()
    tree = formal.Workspace()
    listed = perf_counter_ns()
    count = len(tree.names)
    if not count:
        raise ValueError('측정할 파일이 없습니다')
    paths = sorted(tree.names)
    if sample and sample < count:
        # Pick the middle of each equal-sized interval, not just the first directory.
        paths = [paths[(2 * n + 1) * count // (2 * sample)] for n in range(sample)]
    print(f'{step} 전체 {count}개 중 {len(paths)}개 지문 계산 시작', file=sys.stderr, flush=True)
    chosen = perf_counter_ns()
    if serial:
        for path in paths:
            tree[path]
    else:
        tree.prefetch(paths)
    done = perf_counter_ns()
    print(f'{step} 지문 계산 완료', file=sys.stderr, flush=True)
    return tree, paths, {'list_ms': formal.milliseconds(listed - start), 'hash_ms': formal.milliseconds(done - chosen),
                         'total_ms': formal.milliseconds(done - start), 'files': count,
                         'hashed_files': tree.hashed, 'hashed_bytes': tree.bytes_hashed}


def head_revision():
    head = subprocess.run(['git', 'rev-parse', '--verify', '--quiet', 'HEAD'], capture_output=True, text=True)
    return head.stdout.strip() or None


def environment():
    git = subprocess.run(['git', '--version'], capture_output=True, text=True)
    return {'runner': {name: formal.file_hash(Path(__file__).with_name(name)) for name in MEASURED},
            'python': f'{platform.python_implementation()} {platform.python_version()}',
            'git': git.stdout.strip(), 'platform': platform.platform(), 'cpu_count': os.cpu_count()}


def compare_hashing(root, pairs, sample=None):
    """Alternate one access per path with `prefetch` over one unchanged work tree."""
    if pairs < 1:
        raise ValueError('--pairs에는 양의 정수가 필요합니다')
    if sample is not None and sample < 1:
        raise ValueError('--sample에는 양의 정수가 필요합니다')
    setup = environment()
    with chdir(root):
        if not Path('.git').exists():
            raise ValueError('Git 작업 트리 루트가 필요합니다')
        head = head_revision()
        reference = None

        def run(step, method):
            nonlocal reference
            tree, paths, cost = scan(step, sample, method == 'serial')
            # Already hashed: comparing reads nothing again.
            identity = sorted(tree.names), {path: tree[path] for path in paths}, cost['hashed_bytes']
            if reference is None:
                reference = identity
            elif identity != reference:
                raise ValueError('측정 중 경로 목록 또는 측정 대상의 내용이 바뀌었습니다')
            return {'method': method, **cost}

        # The first read may come from disk. It is reported apart and not part of the medians.
        warmup = run('준비', 'current')
        runs = []
        for pair in range(1, pairs + 1):
            order = ('serial', 'current') if pair % 2 else ('current', 'serial')
            runs.extend({'pair': pair, **run(f'{pair}/{pairs} {method}', method)} for method in order)
        if head_revision() != head:
            raise ValueError('측정 중 HEAD가 바뀌었습니다')
    names, fingerprints, _ = reference
    return {'head': head, 'sample': sample, 'pairs': pairs,
            'measures': '파일 열거와 지문 계산만. 검증 명령, 재대조와 전체 실행 시간은 포함하지 않음',
            'identity': {'files': len(names), 'paths_sha256': formal.digest(names),
                         'hashed_files': len(fingerprints), 'fingerprints_sha256': formal.digest(fingerprints),
                         'hashed_bytes': warmup['hashed_bytes']},
            'environment': setup, 'warmup': warmup, 'runs': runs,
            'median': {method: {key: round(median(row[key] for row in runs if row['method'] == method), 3)
                                for key in ('list_ms', 'hash_ms', 'total_ms')}
                       for method in ('serial', 'current')}}


def load_report(path, *, expected_hash=None):
    """Read one receipt that the runner wrote for a single `formal` or `properties` batch."""
    batch = formal.read(path, expected_hash=expected_hash)
    if not isinstance(batch, dict):
        raise ValueError(f'{path}: 실행 결과 객체가 필요합니다')
    scope = 'properties' if 'selection' in batch else 'formal'
    items = runner_batch(batch, scope, path)
    metrics = batch['metrics']
    if 'input_cost' in metrics:
        cost = metrics['input_cost']
        where = f'{path}: metrics.input_cost'
        fields(cost, {'collect', 'recheck', 'unclassified'}, set(), where)
        fields(cost['unclassified'], {'files', 'bytes', 'changed', 'rerun', 'paths', 'omitted'}, set(),
               f'{where}.unclassified')
        for stage, prefix in (('collect', ''), ('recheck', 'recheck_')):
            if stage == 'recheck' and cost[stage] is None:
                if metrics['executed']:
                    raise ValueError(f'{where}: 실행 후 재대조 비용 누락')
                continue
            row = cost[stage]
            fields(row, {'list_ms', 'read_wall_ms', 'unclassified', 'other'}, set(), f'{where}.{stage}')
            for group in ('unclassified', 'other'):
                fields(row[group], {'files', 'bytes', 'work_ms'}, set(), f'{where}.{stage}.{group}')
            for key in ('files', 'bytes'):
                counts = [row[group][key] for group in ('unclassified', 'other')]
                if (any(type(n) is not int or n < 0 for n in counts)
                        or sum(counts) != metrics.get(f'{prefix}hashed_{key}')):
                    raise ValueError(f'{where}.{stage}: 지문 계산 {key} 합계 불일치')
            times = [row['list_ms'], row['read_wall_ms'], row['unclassified']['work_ms'], row['other']['work_ms']]
            if any(type(n) not in (int, float) or n < 0 or not math.isfinite(n) for n in times):
                raise ValueError(f'{where}.{stage}: 잘못된 작업 시간')
    for check, item in items.items():
        if item['run']['origin'] == 'executed' and 'duration_ms' not in item['run']:
            raise ValueError(f'{path}: {check} 실행 시간 누락')
    if 'timeline' in metrics:
        timeline, where = metrics['timeline'], f'{path}: metrics.timeline'
        ran = {check for check, item in items.items() if item['run']['origin'] == 'executed'}
        if not isinstance(timeline, dict) or timeline.keys() != ran:
            raise ValueError(f'{where}: 실행한 검사와 시간 구간의 ID 불일치')
        if ran:
            jobs, limit = metrics.get('jobs'), recorded(metrics, 'execute_ms', path)
            if type(jobs) is not int or jobs < 1 or limit is None:
                raise ValueError(f'{where}: jobs와 execute_ms 기록이 필요합니다')
            for check, row in timeline.items():
                fields(row, {'start_ms', 'end_ms'}, set(), f'{where}.{check}')
                times = row['start_ms'], row['end_ms']
                if (any(type(n) not in (int, float) or not math.isfinite(n) for n in times)
                        or not 0 <= times[0] <= times[1] <= limit):
                    raise ValueError(f'{where}.{check}: 잘못된 시간 구간')
    return scope, batch, items


def check_costs(items, unmatched=()):
    """One row per executed implementation check, not per input path or unittest method."""
    rows = {}
    for check, item in items.items():
        if check not in unmatched:
            workload = item['run'].get('workload', {})
            rows[check] = {'status': item['status'], 'duration_ms': item['run']['duration_ms'],
                           **formal.case_cost(workload), 'children': child_costs(workload)}
    return rows


def schedule(metrics):
    """Worker occupancy from recorded check intervals. None without them, as in receipts that predate them.

    Serial checks are barriers: each is a segment of its own, and so is every run of other checks between
    them. `last_check` finished its segment and `alone_ms` is how long it was the only one still running there.
    This is what happened, not a critical path or a predicted saving.
    """
    if not (timeline := metrics.get('timeline')):
        return None
    jobs, execute = metrics['jobs'], metrics['execute_ms']
    serial = set(metrics.get('serial', ()))
    spans = {check: row['end_ms'] - row['start_ms'] for check, row in timeline.items()}
    work = sum(spans.values())
    segments = None
    # One worker runs everything in order, so every check extends completion by its own time.
    if jobs > 1:
        segments, opened = [], 0
        ordered = sorted(timeline, key=lambda check: (timeline[check]['start_ms'], check))
        for exclusive, group in groupby(ordered, key=serial.__contains__):
            for members in [[check] for check in group] if exclusive else [list(group)]:
                *others, last = sorted(members, key=lambda check: (timeline[check]['end_ms'], check))
                end = timeline[last]['end_ms']
                overlapped = max(timeline[last]['start_ms'], timeline[others[-1]]['end_ms'] if others else 0)
                busy = sum(spans[check] for check in members)
                segments.append({'serial': exclusive, 'checks': len(members), 'wall_ms': round(end - opened, 3),
                                 'work_ms': round(busy, 3), 'idle_ms': round(jobs * (end - opened) - busy, 3),
                                 'last_check': last, 'alone_ms': round(end - overlapped, 3)})
                opened = end
    return {'jobs': jobs, 'execute_ms': execute, 'work_ms': round(work, 3),
            'idle_ms': round(jobs * execute - work, 3),
            'serial_idle_ms': round((jobs - 1) * sum(spans[check] for check in serial & spans.keys()), 3),
            'segments': segments}


def _shared_trait(values, top, total='ms'):
    """Two or more checks with one recorded trait: a list to review, not proof that work repeats."""
    if len(values) < 2:
        return None
    return {'count': len(values), total: round(sum(values.values()), 3),
            'checks': heapq.nsmallest(top, values, key=lambda check: (-values[check], check))}


def hotspots(items, metrics, kinds=None, unmatched=None, top=10):
    """Rank the commands this batch ran by their share of its summed command time.

    The sum adds parallel commands, so it is not elapsed time. Reused results ran earlier and excluded checks
    did not run: both are only counted. Phases appear only where the check measured them. `review` lists
    candidates from recorded kinds, phases and tool observations; time alone never puts a check there.
    `review.children` ranks reported child measurements, also of a single check; they may overlap.
    """
    executed = {check: item for check, item in items.items() if item['run']['origin'] == 'executed'}
    total = sum(item['run']['duration_ms'] for item in executed.values())

    def share(ms):
        return round(100 * ms / total, 2) if total else None

    def measured(item):
        times = workload_ms(item['run'].get('workload', {}))
        return {phase: times[f'{phase}_ms'] for phase in PHASES if times[f'{phase}_ms'] is not None}

    phases = {check: measured(item) for check, item in executed.items()}
    rows, cumulative = [], 0
    for check in heapq.nsmallest(top, executed, key=lambda check: (-executed[check]['run']['duration_ms'], check)):
        item = executed[check]
        duration = item['run']['duration_ms']
        cumulative += duration
        row = {'check': check, 'percent': share(duration), 'cumulative_percent': share(cumulative),
               'duration_ms': duration, 'status': item['status'], 'kind': kinds.get(check) if kinds else None,
               'phases_ms': phases[check] or None}
        if unmatched and check in unmatched:
            row['unmatched'] = unmatched[check]
        rows.append(row)
    by_kind = None
    if kinds is not None:
        grouped = defaultdict(lambda: [0, 0])
        for check, item in executed.items():
            group = grouped[kinds.get(check, 'unknown')]
            group[0] += 1
            group[1] += item['run']['duration_ms']
        by_kind = {kind: {'checks': count, 'ms': round(ms, 3), 'percent': share(ms)}
                   for kind, (count, ms) in sorted(grouped.items(), key=lambda pair: (-pair[1][1], pair[0]))}
    by_phase = {}
    for phase in PHASES:
        values = [row[phase] for row in phases.values() if phase in row]
        by_phase[phase] = {'checks': len(values), 'ms': round(sum(values), 3)} if values else None
    durations = {check: item['run']['duration_ms'] for check, item in executed.items()}
    fixed = None
    if kinds is not None:
        tests = (check for check in durations if kinds.get(check) == 'test')
        fixed = [{'check': check, 'duration_ms': durations[check], 'percent': share(durations[check])}
                 for check in heapq.nsmallest(top, tests, key=lambda check: (-durations[check], check))]
    repeated = {phase: _shared_trait({check: row[phase] for check, row in phases.items() if row.get(phase)}, top)
                for phase in ('setup', 'build')}
    spawn = {key: item['run']['spawn_ms'] for key, item in executed.items() if 'spawn_ms' in item['run']}
    repeated['spawn'] = _shared_trait(spawn, top)
    methods = ((ns, check, name) for check, item in executed.items()
               if item['status'] == 'passed' and (kinds or {}).get(check) == 'test'
               for name, ns in item.get('test_ns', {}).items())
    slow = [{'check': check, 'test': name, 'duration_ms': ns / 1_000_000}
            for ns, check, name in heapq.nsmallest(top, methods, key=lambda row: (-row[0], row[1], row[2]))]
    repeated['cargo_rebuilt'] = _shared_trait(
        {check: units for check, item in executed.items()
         if (units := item.get('tool_observations', {}).get('cargo_rebuilt'))}, top, 'units')
    # Serial checks were declared to need the machine alone, so they are no batching candidates.
    serial, versions = set(metrics.get('serial', ())), defaultdict(dict)
    for check, item in executed.items():
        version = item.get('tool_observations', {}).get('python_version')
        if version and item['status'] == 'passed' and check not in serial and (kinds or {}).get(check) != 'proof':
            versions[version][check] = durations[check]
    children = ({'check': check, **child} for check, item in executed.items()
                for child in child_costs(item['run'].get('workload', {})) or ())
    slow_children = heapq.nsmallest(top, children, key=lambda row: (-row['duration_ms'], row['check'],
                                                                    row['kind'], row['id']))
    review = {'basis': '검토 후보. 시험의 독립성·공유 상태와 작업의 중복 여부는 확인하지 않음. '
                       '하위 측정은 동시에 진행될 수 있어 합계가 경과 시간이 아님',
              'fixed_tests': fixed, 'slow_tests': slow or None, 'children': slow_children or None,
              'repeated': repeated,
              'python_batches': [{'python_version': version, **group} for version, checks in sorted(versions.items())
                                 if (group := _shared_trait(checks, top))]}
    return {'command_ms': round(total, 3) if executed else None,
            'checks': {'executed': len(executed), 'reused': metrics['reused'], 'excluded': metrics['excluded']},
            'top': rows, 'by_kind': by_kind, 'phases': by_phase, 'review': review, 'schedule': schedule(metrics)}


def policy_kinds(inventory):
    return {check: entry['kind'] for check, entry in inventory['check_policy'].items()}


def adopted_kinds(inventory_hash):
    """Kinds only from the very inventory bytes the batch ran with. Anything else stays unknown."""
    if not formal.INVENTORY.is_file():
        return None
    data, digest = formal.read_inventory(formal.INVENTORY)
    return policy_kinds(data) if digest == inventory_hash else None


def costs(tree, groups, report, top):
    """Attribute measured time only to checks whose execution record and inputs still match this tree."""
    scope, batch, items = report
    selection = batch.get('selection', {})
    ran = set(selection.get('groups', ()))
    partial = selection.get('mode') in ('changed', 'no_changes')
    summaries, unmatched, known = [], {}, set()
    matched = matched_ms = 0
    for name, implementation, commands, selected in groups:
        summary = {'measured': 0, 'ms': 0, 'reused': 0, 'unmatched': 0, 'excluded': 0, 'absent': 0}
        summaries.append(summary)
        in_scope = implementation == (scope == 'properties')
        record = stale = None
        for check in commands:
            item = items.get(check) if in_scope else None
            if item is None:
                summary['excluded' if in_scope and partial and name not in ran else 'absent'] += 1
                continue
            known.add(check)
            if item['run']['origin'] == 'reused':
                summary['reused'] += 1
                continue
            if record is None:
                record = formal.previous(name) or {'results': {}}
            if record['results'].get(check) != item:
                problem = '이 작업 트리의 마지막 실행 기록과 다름'
            else:
                if stale is None:
                    files = record['inputs']['files']
                    stale = files.keys() != selected or any(tree[path] != files[path] for path in selected)
                problem = '실행 뒤 입력 변경' if stale else ''
            if problem:
                unmatched[check] = problem
                summary['unmatched'] += 1
            else:
                duration = item['run']['duration_ms']
                summary['measured'] += 1
                summary['ms'] += duration
                matched += 1
                matched_ms += duration
    executed = {check: item['run']['duration_ms'] for check, item in items.items()
                if item['run']['origin'] == 'executed'}
    unmatched.update({check: '현재 기본 명세에 없는 검사' for check in executed.keys() - known})
    total = {'scope': scope, **{key: batch['metrics'][key] for key in ('executed', 'reused', 'excluded')},
             **{key: batch['metrics'].get(key) for key in
                ('target', 'selection_percent', 'reuse_percent', 'elapsed_ms', 'input_cost')},
             'measured_ms': round(sum(executed.values()), 3) if executed else None,
             'matched': {'checks': matched, 'ms': round(matched_ms, 3) if matched else None},
             'unmatched': dict(sorted(unmatched.items()))}
    if scope == 'properties':
        total['checks'] = check_costs(items, unmatched)
    total['hotspots'] = hotspots(items, batch['metrics'], adopted_kinds(batch['inventory_hash']), unmatched, top)
    return total, summaries


def impact(tree, paths, validator, top=10, report=None):
    """Count explicit input owners, not predicted passes, cache hits or wall time."""
    unknown = set(paths) - tree.names
    if unknown:
        raise ValueError(f'측정 범위에 없는 파일: {sorted(unknown)}')
    groups, owners = [], defaultdict(lambda: [0, 0])
    group_count = total_commands = 0
    checks, commands = {}, {}
    models = formal.design_folders()
    properties = ((formal.property_group(folder), folder) for folder in formal.property_folders())
    for name, folder in chain(models.items(), properties):
        data = formal.manifest(folder, validator)
        selected = formal.inputs(folder, data, tree)
        implementation = folder.is_relative_to(formal.PROPERTIES)
        formal.register_commands(data, name, implementation, checks, commands)
        group_count += 1
        total_commands += len(data['commands'])
        if report:
            groups.append((name, implementation, data['commands'].keys(), selected))
        for path in selected:
            counts = owners[path]
            counts[0] += 1
            counts[1] += len(data['commands'])
    if not group_count:
        raise ValueError('의존성 분석에는 v1 기본 실행 명세가 필요합니다')
    ranked = heapq.nsmallest(top, owners, key=lambda path: (-owners[path][1], -owners[path][0], path))
    result = {'groups': group_count, 'commands': total_commands}
    summaries = []
    if report:
        result['cost'], summaries = costs(tree, groups, report, top)

    def describe(path):
        count, commands = owners.get(path, (0, 0))
        row = {'groups': count, 'group_percent': round(100 * count / group_count, 2),
               'commands': commands, 'command_percent': round(100 * commands / total_commands, 2)}
        if report:
            cost = dict.fromkeys(('measured', 'ms', 'reused', 'unmatched', 'excluded', 'absent'), 0)
            for (_, _, _, selected), summary in zip(groups, summaries):
                if path in selected:
                    for key, value in summary.items():
                        cost[key] += value
            cost['ms'] = round(cost['ms'], 3) if cost['measured'] else None
            row['cost'] = cost
        return row

    result['owners'] = {path: describe(path) for path in paths}
    result['top'] = [{'file': path, **describe(path)} for path in ranked]
    return result


def changes(reason):
    """Split one selection reason into the recorded changes and the number the runner left out."""
    if reason in RERUNS or reason.startswith('검사 규칙 또는 조건 변경'):
        return [], 0
    omitted = re.fullmatch(r'(.*) 외 (\d+)개', reason)
    head, count = (omitted[1], int(omitted[2])) if omitted else (reason, 0)
    return head.split(', '), count


def recorded(metrics, key, path):
    """A missing measurement stays unknown; it is not zero."""
    value = metrics.get(key)
    if value is not None and (type(value) not in (int, float) or value < 0 or not math.isfinite(value)):
        raise ValueError(f'{path}: metrics.{key} 오류')
    return value


def input_totals(metrics):
    """Input cost without the per-directory rows. Receipts that predate it stay unmeasured, not zero."""
    if (cost := metrics.get('input_cost')) is None:
        return None
    return dict(cost, unclassified={key: value for key, value in cost['unclassified'].items()
                                    if key not in ('paths', 'omitted')})


def measured_run(path, *, expected_hash=None):
    """Accept a receipt of an untargeted batch that records what it cost."""
    scope, batch, items = load_report(path, expected_hash=expected_hash)
    metrics, selection = batch['metrics'], batch.get('selection')
    reasons = metrics.get('reasons')
    if not isinstance(reasons, dict) or not all(isinstance(why, str) and why for why in reasons.values()):
        raise ValueError(f'{path}: 선택 이유 기록(metrics.reasons)이 없습니다')
    if type(metrics.get('jobs')) is not int or not 0 <= metrics['jobs'] <= 32:
        raise ValueError(f'{path}: 동시 실행 상한 기록 오류')
    if not isinstance(batch.get('ci', {}), dict):
        raise ValueError(f'{path}: CI 식별 정보 오류')
    if 'target' not in metrics or metrics['target'] is not None or selection and selection['mode'] == 'subsystem':
        raise ValueError(f'{path}: 대상을 지정한 실행은 비교할 수 없습니다')
    status = dict.fromkeys(STATUSES, 0)
    for item in items.values():
        status[item['status']] += 1
    elapsed, files = recorded(metrics, 'elapsed_ms', path), metrics.get('files')
    if not elapsed or type(files) is not int or files < 1:
        raise ValueError(f'{path}: 전체 시간(metrics.elapsed_ms) 또는 파일 수(metrics.files)가 없습니다')
    return scope, batch, items, status


def series_run(label, path):
    """Accept a receipt only for the role it has in the series."""
    scope, batch, items, status = measured_run(path)
    metrics = batch['metrics']
    reasons, mode = metrics['reasons'], batch.get('selection', {}).get('mode')
    if label == 'full':
        if metrics['reused'] or metrics['excluded'] or not metrics['executed'] or not reasons:
            raise ValueError(f'{path}: FULL은 재사용·제외 없이 전체를 실행한 보고서여야 합니다')
    elif '강제 실행' in reasons.values() or mode == 'all':
        raise ValueError(f'{path}: {label.upper()}는 --fresh 없는 설계 검사 또는 --changed 구현 검사여야 합니다')
    return scope, batch, items, status


def compare_series(paths):
    """Compare saved full, unchanged, private-change and shared-change receipts of one checkout and catalog."""
    runs = [series_run(label, path) for label, path in zip(SERIES, paths, strict=True)]
    scope, first, checks, first_status = runs[0]
    base = first['metrics']
    groups = base['reasons'].keys()
    commands = base['executed']
    # The runner records min(--jobs, scheduled), so a smaller batch may legitimately report fewer workers.
    jobs = [batch['metrics'].get('jobs') for _, batch, _, _ in runs]
    peak = max(jobs)
    seen_runs, previous, result = set(), [], {}
    for label, path, (kind, batch, items, status), workers in zip(SERIES, paths, runs, jobs):
        metrics, reasons = batch['metrics'], batch['metrics']['reasons']
        if kind != scope:
            raise ValueError(f'{path}: 검사 범위가 FULL({scope})과 다릅니다')
        if (batch['revision'], batch['inventory_hash']) != (first['revision'], first['inventory_hash']):
            raise ValueError(f'{path}: 규칙 목록 버전 또는 지문이 FULL과 다릅니다')
        for key in ('files', 'shared_snapshot', 'serial'):
            if metrics.get(key) != base.get(key):
                raise ValueError(f'{path}: metrics.{key}가 FULL과 다릅니다')
        if batch.get('ci', {}).get('commit') != first.get('ci', {}).get('commit'):
            raise ValueError(f'{path}: CI 대상 커밋이 FULL과 다릅니다')
        if not peak or workers != min(peak, metrics['executed']):
            raise ValueError(f'{path}: 동시 실행 상한이 다른 보고서와 다릅니다')
        if (sum(metrics[key] for key in ('executed', 'reused', 'excluded')) != commands
                or not reasons.keys() <= groups
                or not (items.keys() == checks.keys() if scope == 'formal' else items.keys() <= checks.keys())):
            raise ValueError(f'{path}: 검사 또는 묶음 구성이 FULL과 다릅니다')
        # Two no-change receipts carry no run of their own, so equal content alone is not a copy there.
        if items and batch in previous:
            raise ValueError(f'{path}: 같은 보고서를 두 번 지정했습니다')
        executed = {item['run']['id'] for item in items.values() if item['run']['origin'] == 'executed'}
        if executed & seen_runs:
            raise ValueError(f'{path}: 같은 실행의 보고서를 두 번 지정했습니다')
        outside = sorted(check for check, item in items.items()
                         if item['run']['origin'] == 'reused' and item['run'].get('id') not in seen_runs)
        seen_runs |= executed
        previous.append(batch)

        parsed = {name: changes(why) for name, why in reasons.items()} if label != 'full' else {}
        named = sorted({entry for entries, _ in parsed.values() for entry in entries})
        unclassified = metrics.get('unclassified_changes')
        unexpected, blocked = {}, []
        if status['failed'] or status['not_run']:
            blocked.append('실패 또는 미실행 검사 있음')
        if label != 'full':
            if first_status['failed'] or first_status['not_run']:
                blocked.append('FULL에 실패 또는 미실행 검사 있음')
            if SETUP.intersection(named):
                blocked.append('실행기·환경·도구 변경')
            unexpected = {name: why for name, why in reasons.items() if label == 'unchanged' or not parsed[name][0]}
            if unexpected:
                blocked.append('예상하지 않은 재선택')
            if label == 'unchanged':
                if named or unclassified:
                    blocked.append('무변경 표본에서 입력 변경 발견')
            elif unclassified:
                blocked.append('미분류 경로 변경: 모든 묶음에 영향')
            elif not set(named) - SETUP:
                blocked.append('입력 변경으로 선택한 묶음 없음')
            elif len(named) != 1 or any(count for _, count in parsed.values()):
                blocked.append('변경한 입력을 하나로 한정할 수 없음')
            else:
                affected = sum(bool(entries) for entries, _ in parsed.values())
                if label == 'private' and affected != 1:
                    blocked.append('단독 입력 변경이 여러 묶음을 선택')
                if label == 'shared' and affected < 2:
                    blocked.append('공유 입력 변경이 두 묶음 이상에서 확인되지 않음')
            if outside:
                blocked.append('이 시리즈 밖 실행 결과 재사용: ' + ', '.join(outside))
        row = {'report': Path(path).as_posix(), 'mode': batch.get('selection', {}).get('mode'),
               'commands': {key: metrics[key] for key in ('executed', 'reused', 'excluded')},
               'groups': {'selected': len(reasons), 'unselected': len(groups) - len(reasons)},
               'status': status,
               **{key: metrics.get(key) for key in ('selection_percent', 'reuse_percent', 'jobs')},
               **{key: recorded(metrics, key, path) for key in
                  ('elapsed_ms', 'collect_ms', 'plan_ms', 'execute_ms', 'hashed_files', 'hashed_bytes')},
               # Without a selected group the runner performs no recheck and records placeholders.
               'recheck': {key: recorded(metrics, key, path) for key in
                           ('recheck_ms', 'recheck_collect_ms', 'recheck_hashed_files', 'recheck_hashed_bytes')}
                          if reasons else None,
               'reasons': reasons, 'changed': named,
               'omitted_changes': sum(count for _, count in parsed.values()),
               'unclassified_changes': unclassified, 'unexpected_reselection': unexpected,
               'input_cost': metrics.get('input_cost'), 'flags': blocked}
        if scope == 'properties':
            row['checks'] = check_costs(items)
        if label != 'full':
            full = base['elapsed_ms']
            row['vs_full'] = None if blocked else {
                'elapsed_ms_delta': round(metrics['elapsed_ms'] - full, 3),
                'elapsed_percent': round(100 * metrics['elapsed_ms'] / full, 2)}
        result[label] = row
    return {'scope': scope, 'revision': first['revision'], 'inventory_hash': first['inventory_hash'],
            'files': base['files'], 'groups': len(groups), 'commands': commands, 'runs': result}


def trend_entries(paths):
    """Ordered receipts, one index, or downloaded CI artifacts with dated sample indexes."""
    if len(paths) > 1:
        return [{'report': path} for path in paths]

    minimum = '--trend에는 시간 순서의 실행 보고서 또는 색인 항목이 2개 이상 필요합니다'
    if not paths:
        raise ValueError(minimum)
    directory = paths[0].is_dir()
    entries = []
    for path in paths[0].rglob('sample.json') if directory else paths:
        index = formal.read(path)
        if not isinstance(index, list) or not index:
            raise ValueError(f'{path}: 비어 있지 않은 관측 색인 배열이 필요합니다' if directory else minimum)
        for number, entry in enumerate(index):
            where = f'{path}[{number}]'
            fields(entry, {'report'}, {'product', 'environment', 'commit', 'at', 'completion', 'builds'}, where)
            for key in entry.keys() - {'completion', 'builds'}:
                text(entry[key], f'{where}.{key}')
            if type(entry.get('completion', False)) is not bool:
                raise ValueError(f'{where}.completion: true 또는 false가 필요합니다')
            if 'builds' in entry and not entry.get('completion'):
                raise ValueError(f'{where}.builds: 완료 기록(completion)이 필요합니다')
            report = Path(entry['report'])
            if directory and ('at' not in entry or report.anchor or '..' in report.parts
                              or not (path.parent / report).resolve().is_relative_to(path.parent.resolve())):
                raise ValueError(f'{where}: at과 관측 폴더 안의 보고서 상대 경로가 필요합니다')
            entries.append(dict(entry, report=path.parent / report))
    if directory:
        if not entries:
            raise ValueError(f'{paths[0]}: 관측 색인 sample.json이 없습니다')
        entries.sort(key=lambda row: timestamp(row['at'], f"{row['report']}: sample.json.at"))
    elif len(entries) < 2 and not entries[0].get('completion'):
        raise ValueError(minimum)
    return entries


def timestamp(value, where):
    value = text(value, where)
    try:
        at = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f'{where}: 잘못된 실행 시각 {value!r}') from error
    if at.tzinfo is None:
        raise ValueError(f'{where}: 시간대가 있는 시각이 필요합니다')
    return at


def spread(values):
    return {'first': values[0], 'last': values[-1], 'min': min(values), 'median': round(median(values), 3),
            'max': max(values)}


def _log(folder, check, item):
    """The runner log a receipt names, at the same place below an archived or live report folder."""
    folder = folder.resolve()
    relative = Path(item['evidence']).relative_to(formal.OUTPUT)
    log = (folder / relative).resolve()
    if not log.is_relative_to(folder) or not log.is_file() or formal.file_hash(log) != item['run']['log_hash']:
        raise ValueError(f'{folder}: {check} 실행 로그 누락 또는 지문 불일치')
    return relative, log


def _attempt(value):
    """It names evidence and archive folders, so accept only the values formal-verify writes."""
    attempt = text(value, 'completion.attempt')
    if not re.fullmatch('[0-9a-f]{32}', attempt):
        raise ValueError(f'completion.attempt: formal-verify의 시도 ID가 아닙니다: {attempt}')
    return attempt


def _completed_run(path):
    """Bind both axes, the producer originals and the aggregate to one successful formal-verify,
    not to today's checkout."""
    root = path.parent
    receipt = formal.read(root / 'completion.json')
    fields(receipt, {'attempt', 'at', 'reports', 'summary_hash', 'jobs', 'producers', 'verify_ms', 'coverage_ms'},
           {'producer_hashes'}, 'completion')
    attempt = _attempt(receipt['attempt'])
    timestamp(receipt['at'], 'completion.at')
    fields(receipt['producers'], set(), set(PRODUCERS), 'completion.producers')
    for target in receipt['producers'].values():
        text(target, 'completion.producers')
    # Receipts without producers may predate the field. A submitted original without a digest is never accepted.
    hashes = receipt.get('producer_hashes', {})
    fields(hashes, set(receipt['producers']), set(), 'completion.producer_hashes')
    for name in receipt['producers']:
        original = root / f'evidence-{attempt}' / f'{name}.json'
        if not original.is_file() or formal.file_hash(original) != text(hashes[name], 'completion.producer_hashes'):
            raise ValueError(f'{original}: 완료 검사가 받은 {name} 원본 누락 또는 지문 불일치')
    jobs = receipt['jobs']
    if type(jobs) is not int or not 1 <= jobs <= 32:
        raise ValueError(f'{path}: 완료 검사 동시 실행 상한 오류')
    elapsed, coverage = (recorded(receipt, key, path) for key in ('verify_ms', 'coverage_ms'))
    if not elapsed or coverage is None or coverage > elapsed:
        raise ValueError(f'{path}: 완료 검사·집계 시간 오류')

    summary = formal.read(root.parent / 'formal-coverage/summary.json',
                          expected_hash=text(receipt['summary_hash'], 'completion.summary_hash'))
    if not isinstance(summary, dict) or not isinstance(summary.get('properties'), dict):
        raise ValueError(f'{path}: 완료 집계 보고서가 필요합니다')
    axes = {'formal': summary, 'properties': summary['properties']}
    required = {name for name, axis in axes.items() if axis.get('results')}
    fields(receipt['reports'], required, set(), 'completion.reports')
    if path.stem not in required or path.suffix != '.json':
        raise ValueError(f'{path}: 이 완료 검사에 포함되지 않은 원본입니다')
    tests = summary.get('test_results')
    if 'scenarios' in receipt['producers']:
        if not isinstance(tests, dict) or not tests:
            raise ValueError(f'{path}: 이번 실행의 일반 시험 통과 근거가 필요합니다')
        validate_scenario_run(summary, attempt)
    elif tests is not None or summary.get('scenario_run') is not None:
        raise ValueError(f'{path}: 완료 기록에 없는 일반 시험 결과입니다')
    if (summary.get('mutation_run') != (attempt if 'mutations' in receipt['producers'] else None)
            or summary.get('regressions') or not normal_passed(summary)):
        if tests is not None and not all_passed(tests):
            raise ValueError(f'{path}: 이번 실행의 일반 시험 통과 근거가 필요합니다')
        raise ValueError(f'{path}: 이번 실행의 완료 판정과 다릅니다')
    counts, runs = {}, {}
    for name, digest in receipt['reports'].items():
        run = measured_run(root / f'{name}.json', expected_hash=text(digest, name))
        scope, batch, items, status = run
        metrics = batch['metrics']
        if (scope != name or batch['inventory_hash'] != summary.get('inventory_hash')
                or batch['revision'] != summary.get('revision') or items != axes[name]['results']
                or axes[name].get('missing_results') != [] or status['failed'] or status['not_run']
                or metrics['excluded'] or metrics['jobs'] != min(jobs, metrics['executed'])
                or name == 'properties' and (batch['selection']['mode'] != 'all' or metrics['reused'])):
            raise ValueError(f'{path}: {name} 전체 필수 검사와 완료 판정이 다릅니다')
        counts[name] = {key: metrics[key] for key in ('executed', 'reused')}
        runs[name] = run
    selected = runs[path.stem]
    if any(row[1].get('ci') != selected[1].get('ci') for row in runs.values()):
        raise ValueError(f'{path}: 서로 다른 CI 실행이 섞였습니다')
    return selected, dict(receipt, counts=counts), runs, policy_kinds(summary)


def _builds(profiles, path, runs):
    """Match each implementation check to exactly one build and to its archived runner log."""
    if not isinstance(profiles, list) or not profiles or 'properties' not in runs:
        raise ValueError(f'{path}: builds에는 구현 검사와 빌드 조건 목록이 필요합니다')
    items = runs['properties'][2]
    owners = {}
    for profile in profiles:
        fields(profile, {'language', 'toolchain', 'command', 'cache', 'jobs', 'checks'}, set(), 'builds')
        for key in ('language', 'toolchain', 'command'):
            text(profile[key], f'builds.{key}')
        if profile['cache'] not in ('cold', 'warm', 'disabled'):
            raise ValueError('builds.cache: cold, warm, disabled 중 하나가 필요합니다')
        if type(profile['jobs']) is not int or profile['jobs'] < 1:
            raise ValueError('builds.jobs: 빌드 동시 실행 상한은 양의 정수입니다')
        checks = set(unique_ids(profile['checks'], 'builds.checks'))
        if not checks or not checks.isdisjoint(owners) or not checks <= items.keys():
            raise ValueError(f'{path}: builds.checks에 비어 있거나 중복·미등록인 검사가 있습니다')
        settings = {key: value for key, value in profile.items() if key != 'checks'}
        for check in checks:
            if not _log(path.parent, check, items[check])[1].stat().st_size:
                raise ValueError(f'{path}: {check} 실행 로그가 비어 있습니다')
            owners[check] = settings
    if missing := items.keys() - owners.keys():
        raise ValueError(f'{path}: 빌드 조건 누락: {sorted(missing)}')
    return owners


def _workload(items, kinds, missing):
    """Compare work by kind. An elapsed time is never evidence of a workload."""
    result = {}
    for check, item in items.items():
        run = item['run']
        kind = (kinds or {}).get(check)
        sizes = workload_volume(run.get('workload', {}))
        if 'checked_predicates' in sizes:
            sizes['checked_predicates'] = frozenset(sizes['checked_predicates'])
        if kind == 'test':
            sizes['input_hash'] = run['input_hash']
        if run['origin'] == 'executed':
            if kind == 'test' and not item.get('test_ids'):
                missing[check] = 'test_ids'
            elif kind in REQUIRED_STAT and REQUIRED_STAT[kind] not in sizes:
                missing[check] = REQUIRED_STAT[kind]
            elif not kind and not sizes and not item.get('test_ids'):
                missing[check] = 'workload 또는 시험 ID'
            elif not kind and not sizes:
                sizes['input_hash'] = run['input_hash']
        result[check] = dict(sizes, kind=kind, origin=run['origin'], status=item['status'],
                             collected=item['collected'], executed=item['executed'], skipped=item['skipped'],
                             test_ids=frozenset(item.get('test_ids', ())))
    return result


def _changed_work(previous, current):
    def checks(work):
        return {key: value for group in work.values() for key, value in group.items()}

    old, new = checks(previous), checks(current)
    changed = {}
    for check in sorted(old.keys() | new.keys()):
        before, after = old.get(check, {}), new.get(check, {})
        if before != after:
            changed[check] = sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))
    return changed


def _selection(batch):
    if 'selection' in batch:
        selection = batch['selection']
        return selection['mode'], frozenset(selection['groups'])
    return None


def _span(times):
    """Which seven-day intervals since the first time hold a sample, and what four weeks still lack."""
    first = timestamp(times[0], 'at')
    days = [(timestamp(at, 'at') - first).days for at in times]
    span = days[-1]
    observed = {day // 7 for day in days}
    missing = [week + 1 for week in range(span // 7 + 1) if week not in observed]
    return {'span_days': span, 'missing_weeks': len(missing), 'missing_week_numbers': missing,
            'days_short_of_four_weeks': max(0, 28 - span),
            'continuous_multiweek': span >= 14 and not missing,
            'continuous_four_weeks': span >= 28 and not missing}


def _by_week(rows):
    """Number seven-day intervals from the first observation, as `_span` does."""
    first = timestamp(rows[0]['at'], 'at')
    buckets = defaultdict(list)
    for row in rows:
        buckets[(timestamp(row['at'], 'at') - first).days // 7 + 1].append(row)
    return buckets


def _weeks(rows):
    """Seven-day intervals from the first observation. Never fill a gap with zero cost."""
    observations = []
    for number, members in _by_week(rows).items():
        stages = {key: median(row['stages_ms'][key] for row in members) for key in STAGES}
        observations.append({'week': number, 'runs': len(members), 'median_ms': stages,
                             'coverage_ms': median(row['completion']['coverage_ms'] for row in members)
                             if 'completion' in members[0] else None})
    return {**_span([row['at'] for row in rows]), 'observations': observations}


def _completion_cost(windows):
    """Wall time of whole successful formal-verify runs per week. Checks may grow; each week reports how many
    design checks ran and were reused. This is an operating cost, not the like-for-like comparison of `series`."""
    described = []
    for window in windows:
        members, conditions = window['rows'], window['conditions']
        insufficient = [message for message, applies in (
            ('비교 가능한 표본 2개 미만', len(members) < 2),
            ('제품 식별 근거 없음', conditions['product'] is None),
            ('환경 식별 근거 없음', conditions['environment'] is None)) if applies]
        result = {'runs': [row['report'] for row in members], 'changed_from_previous': window['changed'],
                  'insufficient': insufficient, 'verify_ms': None, 'weeks': None}
        if not insufficient:
            observations = []
            for number, week in _by_week(members).items():
                completions = [row['completion'] for row in week]
                observations.append({
                    'week': number, 'runs': len(week),
                    'verify_ms': spread([completion['verify_ms'] for completion in completions]),
                    'coverage_ms': median(completion['coverage_ms'] for completion in completions),
                    'design_checks': {key: median(completion['counts'].get('formal', {}).get(key, 0)
                                                  for completion in completions)
                                      for key in ('executed', 'reused')}})
            result.update(verify_ms=spread([row['completion']['verify_ms'] for row in members]),
                          weeks={**_span([row['at'] for row in members]), 'observations': observations})
        described.append(result)
    comparable = any(not window['insufficient'] for window in described)
    return {'runs': sum(len(window['runs']) for window in described),
            'insufficient': None if comparable else '비교 가능한 구간 없음', 'windows': described}


def trend(paths):
    """Follow saved receipts of one product over time. Times are summarized only under unchanged conditions.

    A four-week comparison additionally needs full runs that each name a full commit ID. Weeks without such a
    sample are listed, never filled; older indexes stay readable as they are.
    """
    rows, idle_receipts, seen_runs, kinds, products = [], set(), set(), set(), set()
    series = {kind: [] for kind in ('full', 'partial', 'none')}
    costs = {kind: [] for kind in ('fresh', 'reused_design')}
    previous_at, epoch = None, 0
    for entry in trend_entries(paths):
        path = entry['report']
        completion = builds = kinds_of_checks = None
        declared = {}
        if entry.get('completion'):
            run, completion, runs, kinds_of_checks = _completed_run(path)
            scope, batch, items, status = run
            if 'builds' in entry:
                declared = _builds(entry['builds'], path, runs)
        else:
            scope, batch, items, status = measured_run(path)
            runs = None
        implementation = runs['properties'][2] if runs and 'properties' in runs else batch['properties']
        if declared or any('tool_observations' in item for item in implementation.values()):
            builds = {key: {'declared': declared.get(key), 'observed': item.get('tool_observations')}
                      for key, item in implementation.items()}
        metrics, ci = batch['metrics'], batch.get('ci', {})
        kinds.add((scope, 'ci' if ci else 'local'))
        if len(kinds) > 1:
            raise ValueError(f'{path}: 설계·구현 범위 또는 CI·로컬 출처가 섞였습니다')
        product, environment = entry.get('product'), entry.get('environment')
        if product:
            products.add(product)
        if len(products) > 1:
            raise ValueError(f'{path}: 서로 다른 제품이 섞였습니다')
        executed = {check: item for check, item in items.items() if item['run']['origin'] == 'executed'}
        ids = {item['run']['id'] for item in executed.values()}
        if ids & seen_runs:
            raise ValueError(f'{path}: 같은 실행의 보고서를 두 번 지정했습니다')
        seen_runs.update(ids)
        if not ids:
            # No fresh ID on cache-only runs. Retain a digest rather than every historical receipt.
            digest = hashlib.sha256(json.dumps(batch, sort_keys=True).encode()).digest()
            if digest in idle_receipts:
                raise ValueError(f'{path}: 같은 실행의 보고서를 두 번 지정했습니다')
            idle_receipts.add(digest)

        # A batch that executed nothing carries no time of its own; reused results keep the original one.
        times = [timestamp(item['run']['at'], f'{path}: {check}.run.at') for check, item in executed.items()]
        at, at_source = (min(times), 'receipt') if times else (None, None)
        if completion and not times:
            at, at_source = timestamp(completion['at'], 'completion.at'), 'completion'
        if 'at' in entry:
            indexed = timestamp(entry['at'], f'{path}: 색인 at')
            if at and at != indexed:
                raise ValueError(f'{path}: 색인 at과 실행 시각이 다릅니다')
            at, at_source = indexed, at_source or 'index'
        if at:
            if previous_at and at <= previous_at:
                raise ValueError(f'{path}: 보고서를 실행 시각 순서로 지정해야 합니다')
            previous_at = at
        if ci and entry.get('commit', ci.get('commit')) != ci.get('commit'):
            raise ValueError(f'{path}: 색인 commit이 CI 대상 커밋과 다릅니다')

        stages = {key: recorded(metrics, key, path) for key in STAGES}
        if missing := [key for key, value in stages.items() if value is None]:
            raise ValueError(f'{path}: 비용 기록 누락: {", ".join(missing)}')
        # A runner, environment or tool change named by any group starts new windows in every series.
        axes = (run[1]['metrics'] for run in runs.values()) if runs else (metrics,)
        if any(SETUP.intersection(changes(why)[0]) for axis in axes for why in axis['reasons'].values()):
            epoch += 1
        commands = {key: metrics[key] for key in ('executed', 'reused', 'excluded')}
        total = sum(commands.values())
        any_reuse = runs and any(group[1]['metrics']['reused'] for group in runs.values())
        kind = 'none' if not commands['executed'] else 'full' if commands['executed'] == total and not any_reuse else 'partial'
        durations = {check: item['run']['duration_ms'] for check, item in executed.items()}
        bottleneck = max(stages, key=stages.get)
        row = {'report': Path(path).as_posix(), 'at': at and at.isoformat(), 'at_source': at_source,
               'commit': ci.get('commit', entry.get('commit')), 'environment': environment, 'kind': kind,
               'files': metrics['files'], 'commands': commands, 'status': status,
               'elapsed_ms': metrics['elapsed_ms'], 'stages_ms': stages,
               'bottleneck': {'stage': bottleneck,
                              'percent': round(100 * stages[bottleneck] / metrics['elapsed_ms'], 2)},
               'checks_ms': durations, 'hotspots': hotspots(items, metrics, kinds_of_checks),
               'input_cost': input_totals(metrics),
               **{key: metrics.get(key) for key in
                  ('selection_percent', 'reuse_percent', 'jobs', 'hashed_files', 'hashed_bytes')}}
        if completion:
            row['completion'] = completion
        if builds:
            row['builds'] = builds
        rows.append(row)

        serial = {name: run[1]['metrics'].get('serial', []) for name, run in runs.items()} if runs else None
        if completion:
            # Completion always runs the implementation afresh, so only design reuse tells the two costs apart.
            reused = completion['counts'].get('formal', {}).get('reused')
            conditions = {'product': product, 'environment': environment,
                          'setup': (epoch, completion['jobs'], serial), 'producers': completion['producers'],
                          'builds': declared}
            windows = costs['reused_design' if reused else 'fresh']
            if not windows or windows[-1]['conditions'] != conditions:
                changed = [name for name, value in conditions.items()
                           if windows and windows[-1]['conditions'][name] != value]
                windows.append({'conditions': conditions, 'changed': changed, 'rows': []})
            windows[-1]['rows'].append(row)

        missing = {}
        groups = {name: run[2] for name, run in runs.items()} if runs else {scope: items}
        work = {name: _workload(group, kinds_of_checks, missing) for name, group in groups.items()}
        conditions = {
            'product': product, 'environment': environment,
            'completion': completion and (completion['jobs'], completion['producers'], completion['counts']),
            'builds': builds,
            'catalog': (batch['revision'], batch['inventory_hash'], total),
            'selection': _selection(runs['properties'][1] if runs and 'properties' in runs else batch),
            'setup': (epoch, metrics['jobs'], metrics.get('serial'), metrics.get('shared_snapshot'), serial),
            'workload': work}
        windows = series[kind]
        if not windows or windows[-1]['conditions'] != conditions:
            changed = [name for name, value in conditions.items()
                       if windows and windows[-1]['conditions'][name] != value]
            changes_by_check = _changed_work(windows[-1]['conditions']['workload'], work) if 'workload' in changed else {}
            windows.append({'conditions': conditions, 'changed': changed, 'rows': [], 'unmeasured': missing,
                            'workload_changes': changes_by_check, 'unpassed': False})
        window = windows[-1]
        window['rows'].append(row)
        window['unpassed'] |= bool(status['failed'] or status['not_run'])

    def describe(window):
        members, conditions = window['rows'], window['conditions']
        insufficient = [message for message, applies in (
            ('비교 가능한 표본 2개 미만', len(members) < 2),
            ('제품 식별 근거 없음', conditions['product'] is None),
            ('환경 식별 근거 없음', conditions['environment'] is None),
            ('실행 시각 근거 없음', any(row['at'] is None for row in members)),
            ('작업량 통계 없는 검사 있음', window['unmeasured']),
            ('실패 또는 미실행 검사 있음', window['unpassed'])) if applies]
        result = {'runs': [row['report'] for row in members], 'changed_from_previous': window['changed'],
                  'insufficient': insufficient, 'missing_workload': window['unmeasured'],
                  'workload_changes': window['workload_changes'],
                  'unpinned_runs': sum(not PINNED.fullmatch(row['commit'] or '') for row in members),
                  'files': {'first': members[0]['files'], 'last': members[-1]['files']},
                  'elapsed_ms': None, 'stages_ms': None, 'checks_ms': None, 'weeks': None}
        if not insufficient:
            result.update(
                weeks=_weeks(members),
                elapsed_ms=spread([row['elapsed_ms'] for row in members]),
                stages_ms={key: spread([row['stages_ms'][key] for row in members]) for key in STAGES},
                checks_ms={check: spread([row['checks_ms'][check] for row in members])
                           for check in members[0]['checks_ms']})
        return result

    summaries = {}
    for kind, windows in series.items():
        described = [describe(window) for window in windows]
        comparable = any(not window['insufficient'] for window in described)
        summaries[kind] = {'runs': sum(len(window['runs']) for window in described),
                           'insufficient': None if comparable else '비교 가능한 구간 없음',
                           'windows': described}
    (scope, source), = kinds
    # Whether samples were taken at all, apart from whether their conditions allow comparing them.
    times = [row['at'] for row in rows if row['at']]
    observed = None
    if times:
        # Only full runs repeat the same work; partial and cache-only runs cannot stand for a week of it.
        comparable = [window for window in summaries['full']['windows']
                      if not window['insufficient'] and not window['unpinned_runs']]
        covered = {report for window in comparable for report in window['runs']}
        first = timestamp(times[0], 'at')
        weeks, compared = set(), set()
        for row in rows:
            if row['at']:
                week = (timestamp(row['at'], 'at') - first).days // 7 + 1
                weeks.add(week)
                if row['report'] in covered:
                    compared.add(week)
        observed = {'first': times[0], 'last': times[-1], 'untimed_runs': len(rows) - len(times), **_span(times),
                    'non_comparable_weeks': sorted(weeks - compared),
                    'comparable_four_weeks': any(window['weeks']['continuous_four_weeks'] for window in comparable)}
    return {'scope': scope, 'source': source, 'product': next(iter(products), None),
            'growth': {'files': spread([row['files'] for row in rows]),
                       'commands': spread([sum(row['commands'].values()) for row in rows])},
            'observed': observed, 'runs': rows, 'series': summaries,
            'completion_cost': {kind: _completion_cost(windows) for kind, windows in costs.items()}}


def compare_selection(development, completed):
    """A partial development pass is not a completion. Compare only against its exact full input plan."""
    scope, dev, selected, status = measured_run(development)
    if scope != 'properties' or dev['selection']['mode'] not in ('changed', 'no_changes'):
        raise ValueError(f'{development}: 개발용 properties --changed 실행이 필요합니다')
    (axis, full, checks, _), receipt, _, _ = _completed_run(completed)
    if axis != 'properties' or status['failed'] or status['not_run']:
        raise ValueError('기본 구현의 완료 원본과 실패·미실행이 없는 개발 원본이 필요합니다')
    if any(dev.get(k) != full.get(k) for k in ('revision', 'inventory_hash', 'ci')):
        raise ValueError('선택 실행과 완료 원본의 규칙 목록 또는 CI 커밋·작업 시도 불일치')
    if 'ci' in dev:
        ci = dev['ci']
        if not PINNED.fullmatch(text(ci.get('commit'), 'ci.commit')):
            raise ValueError('ci.commit: 전체 커밋 ID가 필요합니다')
        text(ci.get('job_id'), 'ci.job_id')
    metrics, base = dev['metrics'], full['metrics']
    plan = formal.digest({check: item['run']['input_hash'] for check, item in checks.items()})
    if (plan != metrics.get('plan_hash') or plan != base.get('plan_hash')
            or not selected.keys() <= checks.keys() or metrics['excluded'] != len(checks) - len(selected)
            or not set(dev['selection']['groups']) <= set(full['selection']['groups'])):
        raise ValueError('선택·제외한 전체 검사 입력과 완료 원본의 plan_hash 불일치 또는 누락')
    for check, item in selected.items():
        run, other = item['run'], checks[check]['run']
        if run['input_hash'] != other['input_hash'] or run['id'] == other['id']:
            raise ValueError(f'{check}: 같은 입력의 독립된 실행이 아닙니다')
    return {'selection': dev['selection'], 'executed': len(selected), 'excluded': metrics['excluded'],
            'development_ms': metrics['elapsed_ms'], 'properties_ms': base['elapsed_ms'],
            'verify_ms': receipt['verify_ms'], 'coverage_ms': receipt['coverage_ms'],
            'development_jobs': metrics['jobs'], 'completion_jobs': receipt['jobs'],
            'selected_checks': sorted(selected), 'not_executed': sorted(checks.keys() - selected.keys())}


def _copy(base, target, relative):
    if not (base / relative).is_file():
        raise ValueError(f'{base / relative}: 보관할 원본이 없습니다')
    destination = target / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(base / relative, destination)


def _stage_completion(root, staging, profiles):
    """Copy what `--trend` reads of the last successful formal-verify, then validate only the copy.

    The layout mirrors the report folder, so hashes and log paths stay those of the original receipts.
    """
    source = (root / formal.OUTPUT).parent
    receipt = Path(formal.OUTPUT.name) / 'completion.json'
    if not (source / receipt).is_file():
        raise ValueError(f'{source / receipt}: 성공한 formal-verify의 완료 기록이 없습니다')
    _copy(source, staging, receipt)
    record = formal.read(staging / receipt)
    if not isinstance(record, dict) or not {'attempt', 'reports', 'producers'} <= record.keys():
        raise ValueError('completion: attempt, reports, producers가 필요합니다')
    # These name files and folders.
    attempt = _attempt(record['attempt'])
    reports, producers = record['reports'], record['producers']
    if not isinstance(reports, dict) or not reports or not reports.keys() <= set(AXES):
        raise ValueError('completion.reports: formal, properties 원본 지문이 필요합니다')
    if not isinstance(producers, dict) or not producers.keys() <= set(PRODUCERS):
        raise ValueError('completion.producers: scenarios, mutations만 지원합니다')
    for axis in reports:
        _copy(source, staging, receipt.with_name(f'{axis}.json'))
    _copy(source, staging, Path('formal-coverage/summary.json'))
    for name in producers:
        _copy(source, staging, receipt.parent / f'evidence-{attempt}' / f'{name}.json')
    focus = 'properties' if 'properties' in reports else 'formal'
    (_, _, items, _), _, runs, _ = _completed_run(staging / receipt.with_name(f'{focus}.json'))
    times = (timestamp(item['run']['at'], 'run.at') for item in items.values() if item['run']['origin'] == 'executed')
    at = min(times, default=timestamp(record['at'], 'completion.at'))
    for axis in reports:
        for check, item in runs[axis][2].items():
            relative, _ = _log(source / receipt.parent, check, item)
            _copy(source, staging, receipt.parent / relative)
            _log(staging / receipt.parent, check, item)
    if profiles is not None:
        _builds(profiles, staging / receipt.with_name('properties.json'), runs)
    return attempt, list(reports), focus, at.isoformat()


def archive(root, folder, product, environment, commit=None, builds=None):
    """Keep one copy of the last completion run and index it once per axis for `--trend`.

    Earlier runs are never rewritten or removed. Repeating the command for the same attempt adds nothing.
    """
    identity = {'product': text(product, '--product'), 'environment': text(environment, '--environment')}
    if commit is not None:
        identity['commit'] = text(commit, '--commit')
    profiles = formal.read(builds) if builds is not None else None
    if builds is not None and profiles is None:
        raise ValueError(f'{builds}: 빌드 조건 목록이 필요합니다')
    folder.mkdir(parents=True, exist_ok=True)
    lock = folder / '.lock'
    try:
        lock.open('x').close()
    except FileExistsError:
        raise ValueError(f'{lock}: 다른 보관이 진행 중입니다. 중단된 실행이 남긴 파일이면 지우세요') from None
    created = None
    candidates = {}
    try:
        with tempfile.TemporaryDirectory(dir=folder, prefix='.staging-') as staging:
            copy = Path(staging) / 'reports'
            attempt, axes, focus, at = _stage_completion(root, copy, profiles)
            # Downloaded CI artifacts can be joined without the persistent per-axis indexes.
            sample = dict(identity, at=at, completion=True, report=f'formal/{focus}.json')
            if profiles is not None:
                sample['builds'] = profiles
            target = folder / attempt
            if not target.exists():
                (copy / 'sample.json').write_text(json.dumps([sample], ensure_ascii=False, indent=2) + '\n',
                                                  encoding='utf-8')
                copy.rename(target)
                created = target
            else:
                # An interrupted earlier call may have kept the copy without indexing it.
                for path in (path for path in copy.rglob('*') if path.is_file()):
                    kept = target / path.relative_to(copy)
                    if not kept.is_file() or kept.read_bytes() != path.read_bytes():
                        raise ValueError(f'{target}: 같은 시도의 보관 원본이 다릅니다. 덮어쓰지 않습니다')
                snapshot = target / 'sample.json'
                if snapshot.exists() and formal.read(snapshot) != [sample]:
                    raise ValueError(f'{snapshot}: 같은 시도의 제품·환경·빌드 조건이 다릅니다')
        indexes = {}
        for axis in axes:
            index = folder / f'{axis}.json'
            entries = formal.read(index) if index.exists() else []
            if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
                raise ValueError(f'{index}: 색인은 항목 배열이어야 합니다')
            report = f'{attempt}/formal/{axis}.json'
            entry = {'report': report, **identity, 'completion': True}
            if profiles is not None and axis == 'properties':
                entry['builds'] = profiles
            existing = next((row for row in entries if row.get('report') == report), None)
            if existing is not None and existing != entry:
                raise ValueError(f'{index}: 같은 시도의 제품·환경·빌드 조건이 다릅니다')
            added = existing is None
            if added:
                entries.append(entry)
                candidates[index] = candidate = folder / f'.{axis}.json.new'
                candidate.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                # The whole index has to stay readable: one product, one source, in time order.
                trend([candidate])
            indexes[axis] = {'index': index.as_posix(), 'entries': len(entries), 'added': added}
        # From here an index may name the copy, so it stays even if a later replacement fails.
        created = None
        for index, candidate in candidates.items():
            os.replace(candidate, index)
    finally:
        for candidate in candidates.values():
            candidate.unlink(missing_ok=True)
        if created:
            shutil.rmtree(created)
        lock.unlink()
    return {'attempt': attempt, 'copy': target.as_posix(), 'indexes': indexes}


def measure(root, paths, sample=None, top=None, report=None):
    if sample is not None and sample < 1:
        raise ValueError('--sample에는 양의 정수가 필요합니다')
    if top is not None and top < 1:
        raise ValueError('--top에는 양의 정수가 필요합니다')
    if sample is not None and report is not None:
        raise ValueError('--report는 입력 전체를 대조하므로 --sample과 함께 쓸 수 없습니다')
    analyze = bool(paths) or top is not None or report is not None
    # Validate manifests with the template's schema, not code or schemas loaded from the measured checkout.
    validator = formal.manifest_validator() if analyze else None
    # A relative report path belongs to the caller, not to the measured checkout.
    loaded = load_report(Path(report)) if report is not None else None
    with chdir(root):
        if not Path('.git').exists():
            raise ValueError('Git 작업 트리 루트가 필요합니다')
        head = head_revision()
        first, selected, initial = scan('1/2', sample)
        second, _, repeated = scan('2/2', sample)
        if first.names != second.names or any(first[name] != second[name] for name in selected):
            raise ValueError('측정 중 경로 목록 또는 측정 대상의 내용이 바뀌었습니다')
        result = {'head': head, 'sample': sample, 'initial': initial, 'repeat': repeated}
        if analyze:
            result['base_inputs'] = impact(second, paths, validator, top or 10, loaded)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, nargs='?', help='측정할 Git 작업 트리 루트')
    parser.add_argument('--series', type=Path, nargs=4, metavar=tuple(label.upper() for label in SERIES),
                        help='따로 저장한 전체·무변경·비공유 입력 변경·공유 입력 변경 실행 보고서 비교 (root 불필요)')
    parser.add_argument('--trend', type=Path, nargs='+', metavar='RUN',
                        help='시간순 실행 보고서들, 제품·환경 식별 색인(JSON 배열) 또는 sample.json들을 담은 폴더로 장기 비용 분석')
    parser.add_argument('--compare-selection', type=Path, nargs=2, metavar=('DEV', 'COMPLETED'),
                        help='같은 입력의 properties --changed 원본과 완료 검사의 properties.json 비교')
    parser.add_argument('--require-four-weeks', action='store_true',
                        help='--trend에서 같은 조건의 28일 관측이 없으면 결과를 출력하고 1 반환')
    parser.add_argument('--change', action='append', default=[], metavar='FILE', help='해당 파일을 쓰는 기본 명세와 검사 수 (반복 가능)')
    parser.add_argument('--sample', type=int, metavar='N', help='전체 경로 중 균등 간격으로 최대 N개만 지문 계산')
    parser.add_argument('--pairs', type=int, metavar='N',
                        help='경로별 직렬 접근과 현재 prefetch(32개 미만은 직렬)를 순서를 바꿔 N쌍 측정')
    parser.add_argument('--top', type=int, metavar='N', help='기본 명세의 검사가 많이 의존하는 상위 N개 파일 (분석 시 기본 10)')
    parser.add_argument('--report', type=Path, metavar='FILE',
                        help='실행기가 저장한 formal.json 또는 properties.json의 실측 검사 시간 분석')
    parser.add_argument('--archive', type=Path, metavar='DIR',
                        help='root에서 마지막으로 성공한 formal-verify의 원본을 DIR에 새로 보관하고 --trend 색인에 추가')
    parser.add_argument('--product', metavar='ID', help='--archive 색인의 제품 식별자')
    parser.add_argument('--environment', metavar='ID', help='--archive 색인의 측정 환경 식별자')
    parser.add_argument('--commit', metavar='SHA', help='--archive 색인에 남길 대상 커밋')
    parser.add_argument('--builds', type=Path, metavar='FILE', help='--archive 색인에 남길 구현 검사 빌드 조건 JSON 배열')
    args = parser.parse_args()
    archived = (args.product, args.environment, args.commit, args.builds)
    if args.require_four_weeks and not args.trend:
        parser.error('--require-four-weeks에는 --trend가 필요합니다')
    if args.compare_selection and any(value not in (None, []) for value in
                                      (*archived, args.archive, args.root, args.trend, args.series, args.change,
                                       args.sample, args.top, args.report, args.pairs)):
        parser.error('--compare-selection은 개발 원본과 완료 원본만 받습니다')
    if args.archive:
        if args.root is None or args.product is None or args.environment is None:
            parser.error('--archive에는 작업 트리 루트, --product, --environment가 필요합니다')
        if any(value not in (None, []) for value in
               (args.series, args.trend, args.change, args.sample, args.top, args.report, args.pairs)):
            parser.error('--archive는 분석 인수와 함께 쓸 수 없습니다')
    elif any(value is not None for value in archived):
        parser.error('--product, --environment, --commit, --builds는 --archive에만 씁니다')
    elif args.series or args.trend:
        if args.series and args.trend or any(value not in (None, []) for value in
                                             (args.root, args.change, args.sample, args.top, args.report, args.pairs)):
            parser.error('--series와 --trend는 저장한 보고서만 읽으므로 다른 인수와 함께 쓸 수 없습니다')
    elif args.root is None and not args.compare_selection:
        parser.error('측정할 Git 작업 트리 루트, --series, --compare-selection 또는 --trend가 필요합니다')
    elif args.pairs is not None and any(value not in (None, []) for value in (args.change, args.top, args.report)):
        parser.error('--pairs는 지문 계산만 비교하므로 --sample 외의 분석 인수와 함께 쓸 수 없습니다')
    try:
        if args.archive:
            result = archive(args.root, args.archive, args.product, args.environment, args.commit, args.builds)
        elif args.series:
            result = compare_series(args.series)
        elif args.trend:
            result = trend(args.trend)
        elif args.compare_selection:
            result = compare_selection(*args.compare_selection)
        elif args.pairs is not None:
            result = compare_hashing(args.root, args.pairs, args.sample)
        else:
            result = measure(args.root, args.change, args.sample, args.top, args.report)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.require_four_weeks and not (result['observed'] or {}).get('comparable_four_weeks'):
            return 1
    except (OSError, ValueError) as error:
        print(f'formal-bench: {error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
