"""Run only explicitly requested maintenance commands and check the resulting evidence."""

import argparse
import json
from datetime import datetime
from pathlib import Path
from statistics import median
import subprocess
import sys
import time

sys.dont_write_bytecode = True

import operations
from comparison import (cell, check_outcomes, durations, evaluate, minimum_issues, problem, render, repair_outcome,
                        summarize, text, validate_review)
from continuity import (check_continuity, check_stability, compare_conditions, condition_lines, condition_map,
                        coverage_status, last_observed, observations, records, scoped)
from evidence import (budget, checksum, collect, digest, environment, fingerprint, now, read,
                      snapshot, validate_change, validate_plan, verify_raw, write)
from gates import command, expand_required, gate_issue, identifier, shared_steps
from ledger import (VERSION, abandon, archive, certify, history, load, select_candidate, update_candidate,
                    update_notes)
from portfolio import analyze, markdown
from replay import new_regressions, replay_issue, replay_specs, validate_defects, validate_replays, verify_repairs
from runtime import confirm_stopped, locked
from scope import covers


def pending(state):
    return state['changes'][-1] if state['changes'] and state['changes'][-1]['decision'] == 'open' else None


def accepted(state):
    return [row for row in state['changes'] if row['decision'] == 'keep']


def expected(state):
    kept = accepted(state)
    return kept[-1]['target'] if kept else state['initial']


def current_plan(state):
    coverage = dict(state['plan']['coverage'])
    for change in accepted(state):
        coverage.update(change['result']['coverage'])
    return dict(state['plan'], coverage=coverage)


def activity(state):
    start = datetime.fromisoformat(state['started'])
    return round((datetime.fromisoformat(state['updated']) - start).total_seconds() * 1000)


def operating_cost(state, runs):
    experiments = {r['sequence']: row['decision'] for row in state['changes'] for batch in row['runs'] for r in batch}
    totals = {}
    for run in runs:
        bucket = experiments.get(run['sequence'], ('replay-' if run.get('replay') else '') + run['side'])
        totals[bucket] = totals.get(bucket, 0) + run['elapsed_ms']
    return dict(state['cost'], commands=totals, spawn_ms=sum(r.get('spawn_ms') or 0 for r in runs),
                parse_ms=sum(r.get('parse_ms', 0) for r in runs))


def product_runs(state, runs):
    # Only these commands ran in the original checkout. Keep trials for cost, stability and raw evidence.
    return [r for r in runs if r['side'] in ('final', 'required', 'probe')
            or r['side'] in ('before', 'baseline') and r['tree'] == state['initial']]


def hotspots(runs):
    samples = [dict(test=r['suite'] + '::' + case, side=r['side'], source=r['path'], **timing)
               for r in runs if not r['warmup'] for case, timing in r.get('timings', {}).items()]
    return sorted(samples, key=lambda x: x.get('duration_ms', -1), reverse=True)[:10]


def summarize_run(state, prior=()):
    plan = current_plan(state)
    runs = records(state)
    environment_id = plan['conditions'] + ' / ' + digest(state['machine'])[:12]
    previous = next((r for r in reversed(prior) if r.get('complete') and r['environment'] == environment_id), {})
    actual = product_runs(state, runs)
    coverage, proofs = coverage_status(state, plan, actual, expected(state), previous.get('attestations', {}))
    conditions = condition_map(plan)
    entry = condition_map(state['plan']) if state['changes'] else conditions
    changes = compare_conditions(previous.get('conditions'), entry, plan.get('condition_approvals', {}))
    measurements = []
    for row in accepted(state):
        result = row['result']
        if row['change']['goal'] in ('repair', 'coverage'):
            continue
        selected = scoped(plan, row['suites'])
        workload = digest([selected['suites'], sorted(result['after']), summarize(row['runs'][-1])['workload']])
        times = result['times']
        measurement = dict(id=row['candidate']['id'], workload=workload, goal=row['change']['goal'],
                           before_samples=times['before'], after_samples=times['after'],
                           before_ms=round(median(times['before'])), after_ms=round(median(times['after'])),
                           accepted=state['complete'], resumed=row.get('resumed', False))
        if row['change']['goal'] == 'speed' and not row.get('resumed'):
            measurement['investment_ms'] = sum(r['elapsed_ms'] for batch in row['runs'] for r in batch)
            if 'operating_ms' in row:
                measurement['operating_ms'] = row['operating_ms']
        if 'frequency' in row['candidate']:
            measurement['frequency'] = row['candidate']['frequency']
        measurements.append(measurement)
    final_sample = None
    if state['complete']:
        final = summarize([r for r in state['finals'][-1]['runs'] if r['side'] == 'final'])
        workload = digest([plan['suites'], sorted(final['cases']), final['workload']])
        final_sample = dict(workload=workload, elapsed_ms=final['ms'])
    return dict(id=state['id'], environment=environment_id, complete=state['complete'], attestations=proofs,
                started=state['started'], elapsed_ms=activity(state), command_ms=sum(r['elapsed_ms'] for r in runs),
                cost=operating_cost(state, runs),
                candidates=state['candidates'], coverage=coverage, observations=observations(actual),
                conditions=conditions, condition_changes=changes, condition_base=previous.get('id') if 'conditions' in previous else None,
                operations=operations.metrics(state),
                timings=hotspots(actual),
                defects=state['defects'], measurements=measurements, final_sample=final_sample)


def morning(state):
    lines = ['# 검증 유지보수: ' + state['plan']['scope'], '',
             '**완료**' if state['complete'] else '**미완료 · 채택 보류**', '', state['status'], '',
             f"기준 버전: {state['revision']} · 시작 {state['started']} · 마지막 기록 {state['updated']}", '',
             markdown(state['analysis']), '', '## 변경 판정', '']
    cost = state['summary']['cost']
    lines.append('시작 시 관찰 조건 비교 기준: ' + (state['summary']['condition_base'] or '미측정'))
    lines += condition_lines(state['summary']['condition_changes'])
    lines += [f"입력 파일 {cost.get('hashed_files', 0):,}회 · {cost.get('hashed_bytes', 0):,}바이트 · "
              f"Git {cost.get('git_calls', 0)}회 {cost.get('git_ms', 0):.1f} ms · "
              f"내용 지문 {cost.get('hash_ms', 0):.1f} ms (입력 대조에 포함)"]
    lines += [f"입력 대조 {cost['snapshots']}회 {cost['snapshot_ms']:.1f} ms · "
              f"원본 재검사 {cost['verify_ms']:.1f} ms · 결과 수집 {cost['parse_ms']:.1f} ms · "
              f"명령 준비 {cost['spawn_ms']:.1f} ms(명령 시간에 포함)", '']
    lines += [f"이력 조회 {cost['history_ms']:.1f} ms · 이전 보고서·저널 기록 {cost['write_ms']:.1f} ms", '',
              '명령 시간 내역(전체 경과에 포함, 사본 준비·수동 대기는 별도 미측정):']
    labels = {'probe': '관찰', 'baseline': '선택 밖 최초 기준', 'keep': '채택 후보', 'open': '진행 중',
              'defer': '보류', 'revert': '기각', 'final': '최종 묶음', 'required': '필수 단계',
              'red': '결함 버전 회귀 확인', 'replay-before': '기존 반례', 'replay-after': '수정 후 반례',
              'replay-final': '최종 반례'}
    for bucket, elapsed in cost['commands'].items():
        lines.append(f"- {labels[bucket]}: {elapsed:,} ms")
    lines.append('')
    if timings := state['summary']['timings']:
        lines += ['### 원본에서 오래 걸린 시험', '', '측정값 상위 10건. 병렬·상하위 시간은 합산하지 않는다.', '',
                  '| 시험 | 단계 | 시간 ms | 시도 | 재시도 ms | 원본 |', '|---|---|---:|---:|---:|---|']
        for item in timings:
            lines.append('| ' + ' | '.join(cell(item.get(key, '미측정')) for key in
                                           ('test', 'side', 'duration_ms', 'attempts', 'retry_ms', 'source')) + ' |')
        lines.append('')
    for test, rule in state['plan'].get('exceptions', {}).items():
        lines.append(f"- 사전 제외(통과 아님): {test} · {rule['status']} · {rule['reason']}")
    for key, obligation in current_plan(state)['coverage'].items():
        if not obligation['tests']:
            lines.append(f"- 관찰 누락: {key} · {obligation['observe']}")
    for key, proof in state['summary']['attestations'].items():
        lines.append(f"- 직접 확인: {key} · 근거 {proof['run']}/{proof['change']} · {proof['evidence']}")
    for row in state['changes']:
        key = row['change']['id']
        decision = ('최종 채택 · 적용 상태와 실행 원본 확인' if state['complete'] and row['decision'] == 'keep'
                    else f"{row['decision']} · {row['reason']}")
        lines.append(f"- [{key}]({key}/comparison.md) · {decision}")
    if state['finals']:
        final = state['finals'][-1]
        lines += ['', '## 최초 기준과 최종 묶음', '', f"최종 입력 지문: {final['tree']}"]
        baseline = next((r for r in accepted(state) if r['base'] == state['initial']
                         and len(r['suites']) == len(state['plan']['suites'])), None)
        suite = [r for r in final['runs'] if r['side'] == 'final']
        if baseline:
            result = baseline['result']
            lines += ['', '변경 전 경과 ms: ' + durations(result['times']['before']),
                      f"변경 전 수집: {len(result['before'])}개"]
        if suite:
            measured = summarize(suite)
            lines.append(f"최종 경과 ms: {measured['ms']} · 수집 {len(measured['cases'])}개 (최종 확인, 단축 판정 아님)")
        for item in final['replays']:
            run = item['run']
            lines.append(f"- 반례 재현 {item['test']} · 입력 {item['witness']['input_sha']} · "
                         f"종료 {run['code']} · {run['path']}")
        for gate, suite_name in final.get('shared', {}).items():
            lines.append(f'- 필수 단계 {gate}: 최종 묶음 {suite_name}의 동일 실행 원본으로 판정')
        for run in final['runs']:
            kind = run.get('kind', 'suite')
            source = '설계 결과 재사용' if run['reused'] else '명령 종료 기준' if kind == 'command' else '직접 실행'
            lines.append(f"- {run['suite']} ({kind}): 종료 {run['code']} · "
                         f"{run.get('error') or run['interruption'] or source} · {run['path']}")
    return '\n'.join(lines) + '\n'


def publish(folder, journal, state, *, changed=False):
    state['updated'] = now()
    start = time.perf_counter()
    prior = history(journal.parent, state['plan']['scope'], state['id'])
    state['cost']['history_ms'] += round((time.perf_counter() - start) * 1000, 3)
    state['summary'] = summarize_run(state, prior)
    state['analysis'] = analyze(state['summary'], prior)
    start = time.perf_counter()
    outputs = {}
    if changed:
        row = state['changes'][-1]
        path = folder / row['change']['id']
        outputs[path / 'comparison.json'] = row
        outputs[path / 'comparison.md'] = render(row)
    closed = state['status'].startswith('중단: ')
    if state['complete'] or closed:
        for row in accepted(state):
            path = folder / row['change']['id']
            # The experimental JSON remains immutable. Render the final decision from the journal.
            outputs[path / 'comparison.md'] = render(row, final=state['complete'], closed=closed)
    outputs[folder / 'summary.json'] = {k: state[k] for k in (
        'version', 'summary', 'analysis', 'status', 'complete', 'ready', 'finals', 'probes', 'baselines')}
    outputs[folder / 'summary.md'] = morning(state)
    for path, data in outputs.items():
        if path.parent.resolve() != path.parent:
            raise ValueError('보고서 경로가 실행 폴더 밖을 가리킵니다.')
        write(path, data)
    state.setdefault('outputs', {}).update({p.relative_to(folder).as_posix(): checksum(p) for p in outputs})
    state['interrupted'] = False
    state['cost']['write_ms'] += round((time.perf_counter() - start) * 1000, 3)
    checkpoint(journal, state)


def checkpoint(journal, state):
    start = time.perf_counter()
    write(journal, state)
    state['cost']['write_ms'] += round((time.perf_counter() - start) * 1000, 3)


def pinned(folder, state, runs=None):
    start = time.perf_counter()
    for run in records(state) if runs is None else runs:
        verify_raw(folder, run)
    state['cost']['verify_ms'] += round((time.perf_counter() - start) * 1000, 3)


def verify(folder, state, raw=True):
    if state['interrupted']:
        raise ValueError('중단된 명령입니다. --resume 후 해당 실험을 보류하세요.')
    if raw:
        for item in state['changes']:
            submission = folder / item['change']['id'] / 'comparison.json'
            if read(submission) != item:
                raise ValueError(f'고정한 실행 기록과 제출 결과가 다릅니다: {submission}')
    for name, sha in state['outputs'].items():
        path = folder / name
        if path.resolve() != path or checksum(path) != sha:
            raise ValueError(f'보고서와 별도 보관한 실행 지문 불일치: {name}')
    if {p.name for p in folder.iterdir() if p.is_dir()} != {'raw', *(r['change']['id'] for r in state['changes'])}:
        raise ValueError('실행 목록과 변경 폴더 불일치')
    if raw:
        pinned(folder, state)


def sample(folder, journal, state, root, side, batch, before, warmup=False, probe=None, names=None):
    # The caller supplies a snapshot taken immediately before scheduling this batch.
    plan = state['plan']
    if side == 'required':
        shared = shared_steps(plan)
        suites = {k: spec for k, spec in expand_required(plan) if k not in shared}
    elif side == 'final':
        suites = dict(plan['suites'])
        steps = dict(expand_required(plan))
        for gate, name in shared_steps(plan).items():
            if steps[gate].get('completion'):
                suites[name] = dict(suites[name], completion=True)
    elif probe:
        name = probe['suite']
        suites = {name: dict(plan['suites'][name])}
        if 'command' in probe:
            suites[name]['command'] = command(probe['command'])
    else:
        suites = plan['suites'] if names is None else {name: plan['suites'][name] for name in names}
    state['interrupted'] = True
    checkpoint(journal, state)
    for name, spec in suites.items():
        row = collect(folder, state, root, name, spec, side, warmup)
        row['tree'] = before
        if probe:
            row['mode'] = probe['mode']
        if side == 'required':
            row['kind'] = spec['kind']
            if issue := gate_issue(spec, row):
                row['error'] = issue
        batch.append(row)
        checkpoint(journal, state)
        if row['interruption'] or row.get('error'):
            break
    if fingerprint(root, state) != before:
        raise ValueError('검증 중 프로젝트 입력 변경')
    return before


def run_replays(folder, journal, state, row, side, root, files, entries):
    if row['change']['goal'] != 'repair':
        return
    if side == 'final':
        verify_repairs(row)
    previous = {item['test']: item['witness'] for item in row['replays'] if item['side'] == 'before'}
    target = digest(files)
    for test, spec, witness in replay_specs(state['plan'], row['change'], files):
        if (root / witness['replay']['input']).is_symlink():
            raise ValueError(f'{test}: 재현 입력은 링크가 아닌 파일이어야 합니다.')
        if side != 'before' and previous.get(test) != witness:
            raise ValueError(f'{test}: 최초 재현 조건이나 입력이 달라졌습니다.')
        state['interrupted'] = True
        checkpoint(journal, state)
        run = collect(folder, state, root, test.partition('::')[0], spec, side)
        run.update(tree=target, replay=True)
        entries.append(dict(test=test, witness=witness, run=run, side=side))
        checkpoint(journal, state)
        if fingerprint(root, state) != target:
            raise ValueError('재현 중 입력 변경')
        if issue := replay_issue(test, spec, run, side):
            raise ValueError(issue)


def measure(folder, journal, state, row, side, warmup=False, *, initial=False):
    root = Path(row[side])
    expected_tree = row['base' if side == 'before' else 'target']
    if not initial and fingerprint(root, state) != expected_tree:
        raise ValueError('회차 사이에 검증 입력이 바뀌었습니다.')
    batch = []
    row['runs'].append(batch)
    sample(folder, journal, state, root, side, batch, expected_tree, warmup, names=row['suites'])
    if side == 'before':
        check_continuity(last_observed(state), batch)
    plan = scoped(current_plan(state), row['suites'])
    if row['change']['goal'] == 'repair':
        for run in batch:
            issue = (check_outcomes(plan, run, repair=True) if side == 'before'
                     else repair_outcome(plan, run, row['result']['violations']))
            if issue:
                raise ValueError(issue)
    elif issue := problem(plan, batch):
        raise ValueError(issue)


def check_new_regressions(args, folder, journal, state, row, before, after):
    tests = new_regressions(row)
    if not tests:
        if args.red:
            raise ValueError('--red는 새 회귀 검사가 있는 수정에서만 사용합니다.')
        return
    if not args.red:
        raise ValueError('새 회귀 검사는 수정 전 구현에 시험만 적용한 --red 사본이 필요합니다.')
    root = args.red.resolve(strict=True)
    red = snapshot(root, state)
    allowed = state['plan']['permissions'].get('tests', ())
    changed = {p for p in row['change']['files'] if any(covers(entry, p) for entry in allowed)}
    if (not changed or changed == set(row['change']['files'])
            or {p for p in red.keys() | before.keys() if red.get(p) != before.get(p)} != changed
            or any(red.get(p) != after.get(p) for p in changed)):
        raise ValueError('결함 사본은 수정 전 제품과 수정 후 시험을 그대로 사용해야 합니다.')
    names = {test.partition('::')[0] for test in tests}
    chosen = [name for name in row['suites'] if name in names]
    row.update(red_tree=digest(red), red_runs=[])
    sample(folder, journal, state, root, 'red', row['red_runs'], row['red_tree'], names=chosen)
    if [r['suite'] for r in row['red_runs']] != chosen:
        raise ValueError('결함 사본의 회귀 시험 누락')
    for run in row['red_runs']:
        if issue := check_outcomes(state['plan'], run, repair=True):
            raise ValueError(issue)
    if fingerprint(args.after.resolve(), state) != row['target']:
        raise ValueError('회귀 확인 중 수정 사본 변경')


def experiment(args, folder, journal, state, project):
    plan = current_plan(state)
    row = pending(state)
    if args.defer or args.reject:
        if not row:
            raise ValueError('진행 중인 변경이 없습니다.')
        row['decision'] = 'defer' if args.defer else 'revert'
        row['reason'] = text(args.defer or args.reject)
        if args.defer:
            update_candidate(state, row['candidate'], 'defer', row['reason'])
        return
    budget(state, folder)
    cost_start = state['cost'].copy()
    source = snapshot(project, state)
    if digest(source) != state['initial']:
        raise ValueError('다른 변경 감지: 원본을 복구하지 말고 작업을 중단하세요.')
    if args.before:
        if row:
            raise ValueError('이전 변경부터 판정하세요.')
        change = read(args.before)
        if change['goal'] != 'repair' and any('failed' in r['cases'].values() for r in last_observed(state).values()):
            raise ValueError('알려진 실패를 수정하기 전에는 다른 최적화를 시작하지 않습니다.')
        validate_change(plan, change)
        if change['id'] == 'raw' or (folder / change['id']).exists():
            raise ValueError('이미 사용한 변경 ID입니다.')
        root = Path(accepted(state)[-1]['after']) if accepted(state) else project
        files = source if root == project else snapshot(root, state)
        if root != project and digest(files) != expected(state):
            raise ValueError('기준 사본 변경')
        names = change['suites']
        selected = scoped(plan, names, change.get('add', {}))
        validate_replays(selected, change)
        candidate = select_candidate(state, change, files)
        extra = plan['suites'].keys() - set(names) - last_observed(state).keys()
        if extra:
            # Establish an independent reference once, never in the timed samples of the selected change.
            sample(folder, journal, state, root, 'baseline', state['baselines'], expected(state),
                   names=[name for name in plan['suites'] if name in extra])
            baseline = [r for r in state['baselines'] if r['suite'] in extra]
            if change['goal'] == 'repair':
                if {r['suite'] for r in baseline} != extra:
                    raise ValueError('선택 밖 최초 기준 누락')
                for run in baseline:
                    if issue := repair_outcome(plan, run, plan.get('known_failures', {})):
                        raise ValueError(issue)
            elif issue := problem(scoped(plan, extra), baseline):
                raise ValueError(issue)
        row = dict(scope=plan['scope'], conditions=plan['conditions'], change=change, runs=[], replays=[],
                   candidate=candidate, started=now(), suites=names, cost_start=cost_start,
                   coverage=selected['coverage'], before=str(root), base=expected(state), revision=state['revision'],
                   decision='open', reason='변경 후 실행 대기')
        state['changes'].append(row)
        run_replays(folder, journal, state, row, 'before', root, files, row['replays'])
        for i in range(change['warmups'] + 1):
            measure(folder, journal, state, row, 'before', i < change['warmups'], initial=i == 0)
        return
    if not row:
        raise ValueError('진행 중인 변경이 없습니다.')
    if row.get('broken'):
        raise ValueError('중단된 변경은 보류·기각만 가능합니다.')
    if row['change']['goal'] != 'repair':
        check_stability(records(state), row['base'])
        if any(run['tree'] == row['base'] and (run['code'] != 0 or run['interruption'] or run.get('error')
               or run['reused'] or check_outcomes(plan, run, partial=run['mode'] == 'isolated')) for run in state['probes']):
            raise ValueError('변경 전 입력에서 실패한 시험을 먼저 해결하세요.')
    base = Path(row['before'])
    before = source if base == project else snapshot(base, state)
    if base != project and digest(before) != row['base']:
        raise ValueError('기준 사본 변경')
    if args.after:
        root = args.after.resolve(strict=True)
        if root == project or 'after' in row:
            raise ValueError('변경 후 실행은 별도 사본에서 한 번만 시작합니다.')
        after = snapshot(root, state)
        changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
        if unexpected := changed ^ set(row['change']['files']):
            raise ValueError(f'고정한 변경 파일과 다른 경로: {sorted(unexpected)}')
        row['target'] = digest(after)
        check_new_regressions(args, folder, journal, state, row, before, after)
        row['after'] = str(root)
        if args.copy_ms is not None:
            row['copy_ms'] = args.copy_ms
        run_replays(folder, journal, state, row, 'after', root, after, row['replays'])
        count = row['change']['warmups']
        for i in range(count + 1):
            measure(folder, journal, state, row, 'after', i < count, initial=i == 0)
        for _ in range(1, row['change']['rounds']):
            measure(folder, journal, state, row, 'before')
            measure(folder, journal, state, row, 'after')
        row['reason'] = '원본·관찰 조건 대조 대기'
    elif args.accept:
        if row['result']['issues'] or 'after' not in row:
            raise ValueError('실험 근거 불충분: 보류·기각하세요.')
        check_stability(records(state), row['target'])
        if row['change']['goal'] == 'repair':
            verify_repairs(row)
        review = read(args.accept)
        validate_review(row['result'], review)
        regressions = regression_tests(state)
        if regressions & row['change'].get('reductions', {}).keys():
            raise ValueError('검출한 실제 결함의 회귀 검사를 줄일 수 없습니다.')
        if fingerprint(Path(row['after']), state) != row['target']:
            raise ValueError('대조 이후 사본 변경')
        if row['change']['goal'] == 'speed' and not row.get('resumed'):
            overhead = {key: round(state['cost'][key] - row['cost_start'][key], 3)
                        for key in ('snapshot_ms', 'verify_ms', 'history_ms', 'write_ms')}
            overhead['parse_ms'] = sum(r['parse_ms'] for batch in row['runs'] for r in batch)
            if 'copy_ms' in row:
                overhead['copy_ms'] = row['copy_ms']
            row['operating_ms'] = overhead
        row.update(review=review, decision='keep', reason='실행 원본과 조건별 직접 대조 확인')


def regression_tests(state):
    required = {spec.get('regression', test) for row in accepted(state)
                for test, spec in row['change'].get('replays', {}).items()}
    for defect in state['analysis']['defects']:
        required.add(defect['test'])
        if replay := defect.get('replay'):
            required.add(replay['regression'])
    return required


def check_suite(state, runs):
    plan = current_plan(state)
    if issue := problem(plan, runs):
        raise ValueError(issue)
    measured = summarize(runs)
    tests = measured['cases'].keys()
    if issues := minimum_issues(plan, measured['workload'], measured['cases']):
        raise ValueError('; '.join(issues))
    if any(measured['cases'].get(test) != 'passed' for test in regression_tests(state)):
        raise ValueError('수정한 실제 결함의 회귀 검사가 빠졌습니다.')
    if any(not row['tests'] or not set(row['tests']) <= tests for row in plan['coverage'].values()):
        raise ValueError('최종 관찰 조건 누락')
    if not set(plan.get('protected', [])) <= tests:
        raise ValueError('필수 보호 시험 누락')
    check_continuity(last_observed(state), runs)
    target = expected(state)
    observed = records(state)
    check_stability(observed, target)
    if any(r['tree'] == target and not r.get('replay') and (
           r['code'] != 0 or r.get('error') or r['interruption']
           or r['side'] != 'required' and (r['reused'] or check_outcomes(plan, r, partial=r.get('mode') == 'isolated')))
           for r in observed):
        raise ValueError('같은 입력에서 첫 실패 또는 미실행을 재시도로 덮을 수 없습니다.')


def check_required(plan, gates, suite):
    steps = list(expand_required(plan))
    shared = shared_steps(plan)
    if [name for name, _ in steps if name not in shared] != [r['suite'] for r in gates]:
        raise ValueError('최종 필수 검사 누락')
    receipts = {r['suite']: r for r in [*suite, *gates]}
    for name, spec in steps:
        row = receipts[shared.get(name, name)]
        if (row['command'] != spec['command'] or row['format'] != spec.get('format')
                or name not in shared and row['kind'] != spec['kind']):
            raise ValueError(f'{name}: 필수 검사 실행 조건 변경')
        if issue := gate_issue(spec, row):
            raise ValueError(f'{name}: {issue}')
    for row in suite:
        inventory = row.get('inventory_hash')
        if inventory and not any(r.get('inventory_hash') == inventory
                                 and row['format'] in r.get('completion', {}).get('reports', {})
                                 for r in receipts.values()):
            raise ValueError(f"{row['suite']}: 같은 규칙 목록에 대한 프로젝트 완료 판정이 필요합니다.")


def finish(folder, journal, state, project):
    if pending(state):
        raise ValueError('판정하지 않은 변경이 남았습니다.')
    if any(replay_issue(item['test'], item['witness']['spec'], item['run'], 'final')
           for attempt in state['finals'] for item in attempt['replays']):
        raise ValueError('앞선 최종 재현 실패를 통과로 덮을 수 없습니다.')
    guard_conditions(state)
    target = expected(state)
    files = snapshot(project, state)
    if digest(files) != target:
        raise ValueError('최종 트리와 채택한 변경의 누적 지문 불일치')
    final = dict(tree=target, runs=[], replays=[])
    state['finals'].append(final)
    for row in accepted(state):
        run_replays(folder, journal, state, row, 'final', project, files, final['replays'])
    batch = final['runs']
    sample(folder, journal, state, project, 'final', batch, target)
    check_suite(state, batch)
    offset = len(batch)
    final['shared'] = shared_steps(state['plan'])
    if any(name not in final['shared'] for name, _ in expand_required(state['plan'])):
        sample(folder, journal, state, project, 'required', batch, target)
    check_required(state['plan'], batch[offset:], batch[:offset])
    budget(state, folder, final=True)
    pinned(folder, state)
    state.update(ready=True, status='최종 실행 통과 · --check로 적용 상태와 근거 대조 필요')


def guard_conditions(state):
    blocked = [r['id'] for r in state['summary']['condition_changes'] if r['blocked']]
    if blocked:
        raise ValueError('승인되지 않은 보호 조건 변경: ' + ', '.join(blocked))


def check(folder, journal, state, project, active):
    verify(folder, state)
    if not state['ready']:
        return 1
    guard_conditions(state)
    target = expected(state)
    final = state['finals'][-1]
    if final['tree'] != target or fingerprint(project, state) != target:
        raise ValueError('현재 프로젝트가 검증한 최종 트리와 다릅니다.')
    repairs = [row for row in accepted(state) if row['change']['goal'] == 'repair']
    for row in repairs:
        verify_repairs(row)
    witnesses = [item['witness'] for row in repairs for item in row['replays'] if item['side'] == 'before']
    if witnesses != [item['witness'] for item in final['replays']]:
        raise ValueError('채택한 반례와 최종 재현 조건이 다릅니다.')
    for item in final['replays']:
        if item['run']['tree'] != target or replay_issue(item['test'], item['witness']['spec'], item['run'], 'final'):
            raise ValueError(f"{item['test']}: 최종 반례 재현 기록 불일치")
    runs = final['runs']
    suite = [r for r in runs if r['side'] == 'final']
    check_suite(state, suite)
    check_required(state['plan'], [r for r in runs if r['side'] == 'required'], suite)
    if not state['complete']:
        if active.read_text(encoding='utf-8') != state['id']:
            raise ValueError('활성 실행이 아닙니다.')
        budget(state, folder, final=True)
        certify(state)
        publish(folder, journal, state)
    if active.exists() and active.read_text(encoding='utf-8') == state['id']:
        archive(journal.parent, state)
        active.unlink()
    print(folder / 'summary.md')
    return 0


def schedule(state, args):
    if not 0 <= args.reserve < args.seconds:
        raise ValueError('전체 시간보다 짧은 마감 여유가 필요합니다.')
    state.update(deadline=time.time() + args.seconds, reserve=args.reserve)


def run(args):
    project = Path.cwd().resolve()
    key = identifier(args.run)
    if args.draft:
        from planning import draft
        print(json.dumps(draft(args.draft), ensure_ascii=False, indent=2))
        return 0
    folder = project / '.work/reports/verification-maintenance' / key
    store = project / '.work/verification-maintenance'
    journal, active = store / (key + '.json'), store / 'active'
    if folder.resolve() != folder or journal.resolve() != journal:
        raise ValueError('실행 폴더와 기록은 프로젝트 안에 위치해야 합니다.')
    if args.operations:
        data = operations.inspect_runs(project, load(journal)['plan']['scope'])
        print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else '\n'.join(operations.lines(data)))
        return 0
    if args.stop:
        if active.read_text(encoding='utf-8') != key:
            raise ValueError('활성 실행이 아닙니다.')
        (folder / 'STOP').touch(exist_ok=True)
        return 0
    with locked(project):
        if args.start:
            if active.exists() or journal.exists() or folder.exists():
                raise ValueError('사용 중이거나 이미 존재하는 실행입니다.')
            plan = read(args.start)
            validate_plan(plan)
            state = dict(version=VERSION, id=key, plan=plan, machine=environment(),
                         started=now(), sequence=0, cost=dict(snapshot_ms=0, snapshots=0, verify_ms=0,
                                                             history_ms=0, write_ms=0),
                         changes=[], probes=[], baselines=[], finals=[], candidates=[], defects=[],
                         ready=False, complete=False, status='기준 고정')
            schedule(state, args)
            if exceptions := plan.get('exceptions'):
                known = history(store, plan['scope'], key)
                if any(issue['test'] in exceptions or issue.get('replay', {}).get('regression') in exceptions
                       for record in known for issue in record['defects']):
                    raise ValueError('실제 결함의 회귀 검사는 사전 제외할 수 없습니다.')
            state['initial'] = fingerprint(project, state)
            (folder / 'raw').mkdir(parents=True)
            publish(folder, journal, state)
            write(active, key)
            print(folder / 'summary.md')
            return 0
        if not args.check and active.read_text(encoding='utf-8') != key:
            raise ValueError('활성 실행이 아닙니다.')
        if args.close is not None:
            text(args.close)
        confirm_stopped(folder / 'RUNNING')
        if args.check:
            return check(folder, journal, load(journal), project, active)
        try:
            state = load(journal)
            if state['interrupted'] and (args.resume or args.close):
                pinned(folder, state)
            else:
                verify(folder, state, raw=bool(args.close))
                if (args.after or args.accept) and (row := pending(state)):
                    pinned(folder, state, (r for batch in row['runs'] for r in batch))
                    pinned(folder, state, (item['run'] for item in row['replays']))
                    pinned(folder, state, row.get('red_runs', ()))
        except (ValueError, OSError, KeyError, TypeError) as exc:
            if not args.close:
                raise
            print(abandon(folder, active, args.close, exc), file=sys.stderr)
            return 1
        if state['complete'] or state['ready'] and not (args.close or args.resume):
            raise ValueError('최종 실행이 끝났습니다. --check로 대조하거나 --close로 중단하세요.')
        if args.resume:
            if fingerprint(project, state) not in (state['initial'], expected(state)):
                raise ValueError('재개할 프로젝트에 다른 변경이 있습니다.')
            schedule(state, args)
        if state['interrupted']:
            state['interruptions'] = state.get('interruptions', 0) + 1
        code = 0
        changed = bool(args.after or args.accept or args.reject or args.defer) and pending(state) is not None
        initial_count = len(state['changes'])
        state['status'] = '미완료: 최종 확인 필요'
        try:
            if args.resume:
                state['resumes'] = state.get('resumes', 0) + 1
                if row := pending(state):
                    row['resumed'] = True
                    if state['interrupted']:
                        row.update(broken=True, reason='이전 명령 중단')
                    changed = True
                (folder / 'STOP').unlink(missing_ok=True)
            elif args.close:
                reason = text(args.close)
                if row := pending(state):
                    row.update(decision='defer', reason=reason)
                    update_candidate(state, row['candidate'], 'defer', reason)
                    changed = True
                state.update(status='중단: ' + reason, ready=False)
                code = 1
            elif args.notes:
                notes = read(args.notes)
                if isinstance(notes, dict) and 'defects' in notes:
                    for item in notes['defects']:
                        if item.keys() - {'test', 'repro', 'id', 'status'} or item['test'] in state['plan'].get('exceptions', {}):
                            raise ValueError('결함 근거는 직접 실행한 검사에서만 가져옵니다.')
                    validate_defects(state, notes)
                update_notes(state, notes)
            elif args.finish:
                finish(folder, journal, state, project)
            elif args.probe:
                probe = read(args.probe)
                if probe['mode'] not in ('first', 'retry', 'isolated', 'suite'):
                    raise ValueError('관찰 모드가 잘못되었습니다.')
                if fingerprint(project, state) != state['initial']:
                    raise ValueError('원래 프로젝트 입력이 달라졌습니다.')
                sample(folder, journal, state, project, 'probe', state['probes'], state['initial'], probe=probe)
                r = state['probes'][-1]
                if (r['code'] != 0 or r.get('error') or r['interruption'] or r['reused']
                        or check_outcomes(state['plan'], r, partial=r['mode'] == 'isolated')):
                    code = 1
            else:
                experiment(args, folder, journal, state, project)
                if args.defer or args.reject:
                    code = 1
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            state['status'] = str(exc) or '중단'
            print(state['status'], file=sys.stderr)
            if state['interrupted'] and (row := pending(state)) and (args.before or args.after or args.resume):
                row.update(broken=True, reason=state['status'])
            code = 1
        changed = changed or initial_count != len(state['changes'])
        if changed:
            row = state['changes'][-1]
            row['runs'] = [batch for batch in row['runs'] if batch]
            selected = scoped(dict(state['plan'], coverage=row['coverage']), row['suites'], row['change'].get('add', {}))
            row['result'] = evaluate(selected, row['change'], row['runs'])
            if 'after' in row and row['change']['goal'] == 'repair':
                try:
                    verify_repairs(row)
                except ValueError as exc:
                    row['result']['issues'].append(str(exc))
            if args.after and row['result']['issues']:
                code = 1
        try:
            publish(folder, journal, state, changed=changed)
        except (ValueError, KeyError, TypeError) as exc:
            if not args.close:
                raise
            print(abandon(folder, active, args.close, exc), file=sys.stderr)
            return 1
        if args.close:
            archive(store, state)
            active.unlink()
        print(folder / 'summary.md')
        return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', help='프로젝트 안에서 고유한 실행 ID')
    actions = parser.add_mutually_exclusive_group(required=True)
    for name in ('draft', 'start', 'before', 'after', 'accept', 'notes', 'probe'):
        actions.add_argument('--' + name, type=Path)
    for name in ('defer', 'reject', 'close'):
        actions.add_argument('--' + name, metavar='REASON')
    for name in ('resume', 'stop', 'finish', 'check'):
        actions.add_argument('--' + name, action='store_true')
    actions.add_argument('--operations', action='store_true', help='같은 범위의 운영·보존 현황 조회')
    parser.add_argument('--json', action='store_true', help='운영 현황 JSON 출력')
    parser.add_argument('--red', type=Path, help='새 회귀 시험만 반영한 결함 사본')
    parser.add_argument('--copy-ms', type=int, help='별도로 측정한 사본 준비 시간(ms)')
    parser.add_argument('--seconds', type=int, default=21600)
    parser.add_argument('--reserve', type=int, default=300)
    try:
        args = parser.parse_args(argv)
        if args.json and not args.operations or (args.red or args.copy_ms is not None) and not args.after:
            parser.error('--json은 --operations에, --red와 --copy-ms는 --after에만 지정합니다.')
        if args.copy_ms is not None and args.copy_ms < 0:
            parser.error('사본 준비 시간은 음수가 될 수 없습니다.')
        return run(args)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        print(f'maintenance: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
