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
import operations_view
from comparison import check_outcomes, evaluate, problem, repair_outcome, summarize, text, validate_review
from continuity import (check_continuity, check_stability, compare_conditions, condition_map, coverage_status,
                        last_observed, observations, records, scoped)
from evidence import (budget, checksum, collect, digest, environment, fingerprint, now, read,
                      snapshot, validate_change, validate_plan, verify_raw, write)
from gates import command, expand_required, gate_issue, identifier, shared_steps
from ledger import (VERSION, abandon, archive, certify, history, load, select_candidate, update_candidate,
                    update_notes)
from portfolio import analyze
from presentation import morning, render
from replay import new_regressions, replay_issue, replay_specs, validate_defects, validate_replays, verify_repairs
from runtime import confirm_stopped, locked
from scope import covers
from verdict import (accepted, check_final, check_required, check_suite, current_plan, expected, guard_conditions,
                     regression_tests, validate_final_review)


def pending(state):
    return state['changes'][-1] if state['changes'] and state['changes'][-1]['decision'] == 'open' else None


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
    # Timings and review reuse are machine-specific. The scope's protection policy is not.
    previous = next((r for r in reversed(prior) if r.get('complete') and r['environment'] == environment_id), {})
    policy = next((r for r in reversed(prior) if r.get('complete') and 'conditions' in r), {})
    actual = product_runs(state, runs)
    coverage, proofs = coverage_status(state, plan, actual, expected(state), previous.get('attestations', {}))
    conditions = condition_map(plan)
    entry = condition_map(state['plan']) if state['changes'] else conditions
    changes = compare_conditions(policy.get('conditions'), entry, plan.get('condition_approvals', {}))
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
                conditions=conditions, condition_changes=changes, condition_base=policy.get('id'),
                operations=operations.metrics(state),
                timings=hotspots(actual),
                defects=state['defects'], measurements=measurements, final_sample=final_sample)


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


def measure(folder, journal, state, row, side, warmup=False):
    # The caller just observed this checkout, or sample() rechecked it after the previous warmup.
    root = Path(row[side])
    expected_tree = row['base' if side == 'before' else 'target']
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


def check_regressions(args, folder, journal, state, row, before, after):
    if row.get('repair_kind') != 'mixed':
        if args.red or new_regressions(row):
            raise ValueError('--red와 새 회귀 검사는 제품과 검증 파일을 함께 고칠 때만 사용합니다.')
        return
    if not args.red:
        raise ValueError('제품과 검증 파일을 함께 변경하면 수정 전 제품에 변경된 시험만 적용한 --red 사본이 필요합니다.')
    root = args.red.resolve(strict=True)
    red = snapshot(root, state)
    changed = set(row['verification_files'])
    if ({p for p in red.keys() | before.keys() if red.get(p) != before.get(p)} != changed
            or any(red.get(p) != after.get(p) for p in changed)):
        raise ValueError('결함 사본은 수정 전 제품과 수정 후 시험을 그대로 사용해야 합니다.')
    replays = row['change']['replays']
    tests = set(replays) | {value['regression'] for value in replays.values() if 'regression' in value}
    names = {test.partition('::')[0] for test in tests}
    chosen = [name for name in row['suites'] if name in names]
    row.update(red_tree=digest(red), red_runs=[])
    run_replays(folder, journal, state, row, 'red', root, red, row['replays'])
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
        if change['goal'] == 'repair':
            allowed = plan['permissions'].get('tests', ())
            verification = [p for p in change['files'] if any(covers(entry, p) for entry in allowed)]
            product = len(verification) < len(change['files'])
            row['repair_kind'] = ('mixed' if verification else 'product') if product else 'tests'
            row['verification_files'] = verification
        state['changes'].append(row)
        run_replays(folder, journal, state, row, 'before', root, files, row['replays'])
        for i in range(change['warmups'] + 1):
            measure(folder, journal, state, row, 'before', i < change['warmups'])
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
        check_regressions(args, folder, journal, state, row, before, after)
        row['after'] = str(root)
        if args.copy_ms is not None:
            row['copy_ms'] = args.copy_ms
        run_replays(folder, journal, state, row, 'after', root, after, row['replays'])
        count = row['change']['warmups']
        for i in range(count + 1):
            measure(folder, journal, state, row, 'after', i < count)
        for _ in range(1, row['change']['rounds']):
            for side, key in (('before', 'base'), ('after', 'target')):
                # A command in the other checkout intervened: never reuse that earlier observation.
                if fingerprint(Path(row[side]), state) != row[key]:
                    raise ValueError('회차 사이에 검증 입력이 바뀌었습니다.')
                measure(folder, journal, state, row, side)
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


def check(folder, journal, state, project, active):
    verify(folder, state)
    if not state['ready']:
        return 1
    guard_conditions(state)
    target = expected(state)
    final = state['finals'][-1]
    if fingerprint(project, state) != target:
        raise ValueError('현재 프로젝트가 검증한 최종 트리와 다릅니다.')
    check_final(state, final)
    if 'review' in final:
        validate_final_review(state, final['review'])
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
        data = operations.inspect_runs(project, load(journal)['plan']['scope'], quick=args.quick, limit=args.limit)
        print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else '\n'.join(operations_view.lines(data)))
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
                verify(folder, state, raw=bool(args.close or args.review))
                if (args.after or args.accept) and (row := pending(state)):
                    pinned(folder, state, (r for batch in row['runs'] for r in batch))
                    pinned(folder, state, (item['run'] for item in row['replays']))
                    pinned(folder, state, row.get('red_runs', ()))
        except (ValueError, OSError, KeyError, TypeError) as exc:
            if not args.close:
                raise
            print(abandon(folder, active, args.close, exc), file=sys.stderr)
            return 1
        if args.review:
            review = read(args.review)
            validate_final_review(state, review)
            final = state['finals'][-1]
            if state['complete'] or 'review' in final or fingerprint(project, state) != final['tree']:
                raise ValueError('이미 검토했거나 최종 검사 이후 입력이 바뀌었습니다.')
            check_final(state, final)
            budget(state, folder, final=True)
            final['review'] = review
            publish(folder, journal, state)
            print(folder / 'summary.md')
            return 0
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
    for name in ('draft', 'start', 'before', 'after', 'accept', 'notes', 'probe', 'review'):
        actions.add_argument('--' + name, type=Path)
    for name in ('defer', 'reject', 'close'):
        actions.add_argument('--' + name, metavar='REASON')
    for name in ('resume', 'stop', 'finish', 'check'):
        actions.add_argument('--' + name, action='store_true')
    actions.add_argument('--operations', action='store_true', help='같은 범위의 운영·보존 현황 조회')
    parser.add_argument('--json', action='store_true', help='운영 현황 JSON 출력')
    detail = parser.add_mutually_exclusive_group()
    detail.add_argument('--quick', action='store_true', help='색인에 보관된 요약만 조회')
    detail.add_argument('--limit', type=int, help='최근 종료 기록 N개만 상세 조회')
    parser.add_argument('--red', type=Path, help='변경한 검증 파일만 반영한 결함 사본')
    parser.add_argument('--copy-ms', type=int, help='별도로 측정한 사본 준비 시간(ms)')
    parser.add_argument('--seconds', type=int, default=21600)
    parser.add_argument('--reserve', type=int, default=300)
    try:
        args = parser.parse_args(argv)
        if (args.json or args.quick or args.limit is not None) and not args.operations:
            parser.error('--quick, --limit, --json은 --operations에만 지정합니다.')
        if args.limit is not None and args.limit <= 0:
            parser.error('--limit는 양수여야 합니다.')
        if (args.red or args.copy_ms is not None) and not args.after:
            parser.error('--red와 --copy-ms는 --after에만 지정합니다.')
        if args.copy_ms is not None and args.copy_ms < 0:
            parser.error('사본 준비 시간은 음수가 될 수 없습니다.')
        return run(args)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        print(f'maintenance: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
