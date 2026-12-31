# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Measure input scans, fingerprint methods, dependencies and saved receipts without executing or writing
anything in the target."""

import argparse
from collections import defaultdict
from contextlib import chdir
import heapq
import json
import math
import os
from pathlib import Path
import platform
import re
from statistics import median
import subprocess
import sys
from time import perf_counter_ns

sys.dont_write_bytecode = True
import formal
from formal_contract import STATUSES, validate_workload


SERIES = ('full', 'unchanged', 'private', 'shared')
# Runner reasons for running a group again although no input changed. Other reasons list what changed.
RERUNS = {'유효한 결과 없음', '공통 입력 지문 누락 또는 손상', '검사 결과 누락', '실행 입력 지문 불일치',
          '검증 규칙 목록 버전 변경', '입력 관찰 불완전', '실행 근거 누락 또는 손상', '이전 검사 실패 또는 미실행'}
# Changes of the measuring setup rather than of the product.
SETUP = {'실행기', '환경', '도구'}
# Files whose bytes decide what a fingerprint measurement means.
MEASURED = ('formal.py', 'formal_workspace.py', 'formal_contract.py', 'formal_bench.py')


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


def load_report(path):
    """Read one receipt that the runner wrote for a single `formal` or `properties` batch."""
    batch = formal.read(path)
    formal.fields(batch, {'revision', 'inventory_hash', 'results', 'properties', 'metrics'}, {'selection', 'ci'}, path)
    # Only implementation receipts record which groups were selected.
    scope, axis, other = 'formal', 'results', 'properties'
    if 'selection' in batch:
        scope, axis, other = 'properties', 'properties', 'results'
        formal.fields(batch['selection'], {'mode', 'groups'}, set(), path)
        groups = formal.strings(batch['selection']['groups'], path)
        mode = batch['selection']['mode']
        if (mode not in ('all', 'subsystem', 'changed', 'no_changes')
                or (mode == 'no_changes') != (not groups) or len(groups) != len(set(groups))
                or any(group != 'properties' and not group.startswith('properties/') for group in groups)):
            raise ValueError(f'{path}: 기본 구현 검사 선택 기록이 아닙니다')
    items, metrics = batch[axis], batch['metrics']
    if not isinstance(items, dict) or batch[other] != {} or not isinstance(metrics, dict):
        raise ValueError(f'{path}: 실행기의 한 배치 보고서가 아닙니다')
    origins, runs = {'executed': 0, 'reused': 0}, set()
    for check, item in items.items():
        run = item.get('run') if isinstance(item, dict) else None
        if not isinstance(run, dict) or run.get('origin') not in ('executed', 'reused'):
            raise ValueError(f'{path}: {check} 실행 근거 누락')
        if item.get('status') not in STATUSES:
            raise ValueError(f'{path}: {check} 검사 상태 누락 또는 오류')
        if scope == 'properties' and 'workload' in run:
            validate_workload(run['workload'], check)
        if run['origin'] == 'reused' and scope != 'formal':
            raise ValueError(f'{path}: 구현 검사 통과는 재사용할 수 없습니다')
        if run.get('scope') != scope:
            raise ValueError(f'{path}: {check} 범위 {run.get("scope")} · formal 또는 properties 보고서만 분석합니다')
        origins[run['origin']] += 1
        if run['origin'] == 'executed':
            duration = run.get('duration_ms')
            if type(duration) not in (int, float) or duration < 0 or not math.isfinite(duration):
                raise ValueError(f'{path}: {check} 실행 시간 누락 또는 오류')
            runs.add(formal.text(run.get('id'), path))
    if (len(runs) > 1 or any(type(metrics.get(key)) is not int or metrics[key] < 0
                            for key in ('executed', 'reused', 'excluded'))
            or any(metrics[key] != count for key, count in origins.items())):
        raise ValueError(f'{path}: 검사별 기록과 배치 집계 불일치')
    return scope, batch, items


def check_costs(items, unmatched=()):
    """One row per executed implementation check, not per input path or unittest method."""
    return {check: {'status': item['status'], 'duration_ms': item['run']['duration_ms'],
                    **formal.case_cost(item['run'].get('workload', {}))}
            for check, item in items.items() if check not in unmatched}


def costs(tree, groups, report):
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
             **{key: batch['metrics'].get(key) for key in ('target', 'selection_percent', 'reuse_percent', 'elapsed_ms')},
             'measured_ms': round(sum(executed.values()), 3) if executed else None,
             'matched': {'checks': matched, 'ms': round(matched_ms, 3) if matched else None},
             'unmatched': dict(sorted(unmatched.items()))}
    if scope == 'properties':
        total['checks'] = check_costs(items, unmatched)
    return total, summaries


def impact(tree, paths, validator, top=10, report=None):
    """Count explicit input owners, not predicted passes, cache hits or wall time."""
    unknown = set(paths) - tree.names
    if unknown:
        raise ValueError(f'측정 범위에 없는 파일: {sorted(unknown)}')
    groups, owners = [], defaultdict(lambda: [0, 0])
    group_count = total_commands = 0
    checks, commands = {}, {}
    folders = [p.parent for p in formal.SKILLS.glob('verify-*/manifest.json')]
    for folder in [*folders, *formal.property_folders()]:
        data = formal.manifest(folder, validator)
        selected = formal.inputs(folder, data, tree)
        implementation = folder.is_relative_to(formal.PROPERTIES)
        name = folder.name
        if implementation:
            name = (Path('properties') / folder.relative_to(formal.PROPERTIES)).as_posix()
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
        result['cost'], summaries = costs(tree, groups, report)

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


def series_run(label, path):
    """Accept a receipt only for the role it has in the series."""
    scope, batch, items = load_report(path)
    metrics, selection = batch['metrics'], batch.get('selection')
    reasons = metrics.get('reasons')
    if not isinstance(reasons, dict) or not all(isinstance(why, str) and why for why in reasons.values()):
        raise ValueError(f'{path}: 선택 이유 기록(metrics.reasons)이 없습니다')
    if type(metrics.get('jobs')) is not int or not 0 <= metrics['jobs'] <= 32:
        raise ValueError(f'{path}: 동시 실행 상한 기록 오류')
    if not isinstance(batch.get('ci', {}), dict):
        raise ValueError(f'{path}: CI 식별 정보 오류')
    mode = selection and selection['mode']
    if 'target' not in metrics or metrics['target'] is not None or mode == 'subsystem':
        raise ValueError(f'{path}: 대상을 지정한 실행은 비교할 수 없습니다')
    if selection and sorted(selection['groups']) != sorted(reasons):
        raise ValueError(f'{path}: 선택 묶음과 선택 이유가 다릅니다')
    if label == 'full':
        if metrics['reused'] or metrics['excluded'] or not metrics['executed'] or not reasons:
            raise ValueError(f'{path}: FULL은 재사용·제외 없이 전체를 실행한 보고서여야 합니다')
    elif '강제 실행' in reasons.values() or mode == 'all':
        raise ValueError(f'{path}: {label.upper()}는 --fresh 없는 설계 검사 또는 --changed 구현 검사여야 합니다')
    status = dict.fromkeys(STATUSES, 0)
    for item in items.values():
        status[item['status']] += 1
    elapsed, files = recorded(metrics, 'elapsed_ms', path), metrics.get('files')
    if not elapsed or type(files) is not int or files < 1:
        raise ValueError(f'{path}: 전체 시간(metrics.elapsed_ms) 또는 파일 수(metrics.files)가 없습니다')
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
               'flags': blocked}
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
    parser.add_argument('--change', action='append', default=[], metavar='FILE', help='해당 파일을 쓰는 기본 명세와 검사 수 (반복 가능)')
    parser.add_argument('--sample', type=int, metavar='N', help='전체 경로 중 균등 간격으로 최대 N개만 지문 계산')
    parser.add_argument('--pairs', type=int, metavar='N',
                        help='경로별 직렬 접근과 현재 prefetch(32개 미만은 직렬)를 순서를 바꿔 N쌍 측정')
    parser.add_argument('--top', type=int, metavar='N', help='기본 명세의 검사가 많이 의존하는 상위 N개 파일 (분석 시 기본 10)')
    parser.add_argument('--report', type=Path, metavar='FILE',
                        help='실행기가 저장한 formal.json 또는 properties.json의 실측 검사 시간 분석')
    args = parser.parse_args()
    if args.series:
        if any(value not in (None, []) for value in
               (args.root, args.change, args.sample, args.top, args.report, args.pairs)):
            parser.error('--series는 저장한 보고서만 읽으므로 다른 인수와 함께 쓸 수 없습니다')
    elif args.root is None:
        parser.error('측정할 Git 작업 트리 루트 또는 --series가 필요합니다')
    elif args.pairs is not None and any(value not in (None, []) for value in (args.change, args.top, args.report)):
        parser.error('--pairs는 지문 계산만 비교하므로 --sample 외의 분석 인수와 함께 쓸 수 없습니다')
    try:
        if args.series:
            result = compare_series(args.series)
        elif args.pairs is not None:
            result = compare_hashing(args.root, args.pairs, args.sample)
        else:
            result = measure(args.root, args.change, args.sample, args.top, args.report)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError) as error:
        print(f'formal-bench: {error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
