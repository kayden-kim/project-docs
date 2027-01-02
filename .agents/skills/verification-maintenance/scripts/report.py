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

from comparison import durations, evaluate, minimum_issues, problem, render, summarize, text, validate_review
from evidence import (budget, checksum, collect, digest, environment, fingerprint, now, read,
                      snapshot, validate_change, validate_plan, verify_raw, write)
from gates import command, expand_required, gate_issue, identifier
from ledger import (VERSION, abandon, archive, certify, history, load, select_candidate, update_candidate,
                    update_notes)
from portfolio import analyze, markdown
from runtime import confirm_stopped, locked, revision


def pending(state):
    return state['changes'][-1] if state['changes'] and state['changes'][-1]['decision'] == 'open' else None


def accepted(state):
    return [row for row in state['changes'] if row['decision'] == 'keep']


def expected(state):
    kept = accepted(state)
    return kept[-1]['target'] if kept else state['initial']


def current_plan(state):
    kept = accepted(state)
    if kept:
        return dict(state['plan'], coverage=kept[-1]['result']['coverage'])
    return state['plan']


def records(state):
    # A probe can precede or follow any experiment. Wall clocks can move during the night.
    rows = [r for change in state['changes'] for batch in change['runs'] for r in batch]
    rows.extend(state['probes'])
    rows.extend(r for attempt in state['finals'] for r in attempt['runs'])
    rows.sort(key=lambda r: r['sequence'])
    return rows


def activity(state):
    start = datetime.fromisoformat(state['started'])
    return round((datetime.fromisoformat(state['updated']) - start).total_seconds() * 1000)


def summarize_run(state):
    plan = current_plan(state)
    observations = []
    seen = {}
    target = expected(state)
    runs = records(state)
    for r in runs:
        for key, value in r['cases'].items():
            test = r['suite'] + '::' + key
            observations.append(dict(test=test, mode=r.get('mode', 'suite'), status=value, tree=r['tree']))
            if r['tree'] == target:
                seen[test] = value
    coverage = []
    grouped = {}
    for row in plan['coverage'].values():
        grouped.setdefault((row['scenario'], row['layer']), []).append(row['tests'])
    for (scenario, layer), obligations in grouped.items():
        tests = sorted(set().union(*obligations))
        reached = sum(seen.get(t) == 'passed' for t in tests)
        direct = state['complete'] and accepted(state) and all(obligations) and reached == len(tests)
        status = 'missing' if not tests else 'direct' if direct else 'partial' if reached else 'unknown'
        coverage.append(dict(scenario=scenario, layer=layer, status=status, tests=tests))
    measurements = []
    for row in accepted(state):
        result = row['result']
        if row['change']['goal'] in ('repair', 'coverage'):
            continue
        workload = digest([plan['suites'], sorted(result['after']), summarize(row['runs'][-1])['workload']])
        times = result['times']
        measurement = dict(id=row['candidate']['id'], workload=workload, goal=row['change']['goal'],
                           before_samples=times['before'], after_samples=times['after'],
                           before_ms=round(median(times['before'])), after_ms=round(median(times['after'])),
                           accepted=state['complete'])
        if row['change']['goal'] == 'speed' and not row.get('resumed'):
            measurement['investment_ms'] = sum(r['elapsed_ms'] for batch in row['runs'] for r in batch)
        if 'frequency' in row['candidate']:
            measurement['frequency'] = row['candidate']['frequency']
        measurements.append(measurement)
    final_sample = None
    if state['complete']:
        final = summarize([r for r in state['finals'][-1]['runs'] if r['side'] == 'final'])
        workload = digest([plan['suites'], sorted(final['cases']), final['workload']])
        final_sample = dict(workload=workload, elapsed_ms=final['ms'])
    return dict(id=state['id'], environment=plan['conditions'] + ' / ' + digest(state['machine'])[:12],
                started=state['started'], elapsed_ms=activity(state), command_ms=sum(r['elapsed_ms'] for r in runs),
                cost=dict(state['cost'], spawn_ms=sum(r.get('spawn_ms') or 0 for r in runs),
                          parse_ms=sum(r.get('parse_ms', 0) for r in runs)),
                candidates=state['candidates'], coverage=coverage, observations=observations,
                defects=state['defects'], measurements=measurements, final_sample=final_sample)


def morning(state):
    lines = ['# 검증 유지보수: ' + state['plan']['scope'], '',
             '**완료**' if state['complete'] else '**미완료 · 채택 보류**', '', state['status'], '',
             f"기준 버전: {state['revision']} · 시작 {state['started']} · 마지막 기록 {state['updated']}", '',
             markdown(state['analysis']), '', '## 변경 판정', '']
    cost = state['summary']['cost']
    lines += [f"입력 대조 {cost['snapshots']}회 {cost['snapshot_ms']:.1f} ms · "
              f"원본 재검사 {cost['verify_ms']:.1f} ms · 결과 수집 {cost['parse_ms']:.1f} ms · "
              f"명령 준비 {cost['spawn_ms']:.1f} ms(명령 시간에 포함)", '']
    for key, obligation in current_plan(state)['coverage'].items():
        if not obligation['tests']:
            lines.append(f"- 관찰 누락: {key} · {obligation['observe']}")
    for row in state['changes']:
        key = row['change']['id']
        lines.append(f"- [{key}]({key}/comparison.md) · {row['decision']} · {row['reason']}")
    if state['finals']:
        final = state['finals'][-1]
        lines += ['', '## 최초 기준과 최종 묶음', '', f"최종 입력 지문: {final['tree']}"]
        baseline = next((r for r in accepted(state) if r['base'] == state['initial']), None)
        suite = [r for r in final['runs'] if r['side'] == 'final']
        if baseline:
            result = baseline['result']
            lines += ['', '변경 전 경과 ms: ' + durations(result['times']['before']),
                      f"변경 전 수집: {len(result['before'])}개"]
        if suite:
            measured = summarize(suite)
            lines.append(f"최종 경과 ms: {measured['ms']} · 수집 {len(measured['cases'])}개 (최종 확인, 단축 판정 아님)")
        for run in final['runs']:
            kind = run.get('kind', 'suite')
            source = '설계 결과 재사용' if run['reused'] else '명령 종료 기준' if kind == 'command' else '직접 실행'
            lines.append(f"- {run['suite']} ({kind}): 종료 {run['code']} · "
                         f"{run.get('error') or run['interruption'] or source} · {run['path']}")
    return '\n'.join(lines) + '\n'


def publish(folder, journal, state, *, changed=False):
    state['updated'] = now()
    state['summary'] = summarize_run(state)
    state['analysis'] = analyze(state['summary'], history(journal.parent, state['plan']['scope'], state['id']))
    outputs = {}
    if changed:
        row = state['changes'][-1]
        path = folder / row['change']['id']
        outputs[path / 'comparison.json'] = row
        outputs[path / 'comparison.md'] = render(row)
    outputs[folder / 'summary.json'] = {k: state[k] for k in (
        'version', 'summary', 'analysis', 'status', 'complete', 'ready', 'finals', 'probes')}
    outputs[folder / 'summary.md'] = morning(state)
    for path, data in outputs.items():
        if path.parent.resolve() != path.parent:
            raise ValueError('보고서 경로가 실행 폴더 밖을 가리킵니다.')
        write(path, data)
    state.setdefault('outputs', {}).update({p.relative_to(folder).as_posix(): checksum(p) for p in outputs})
    state['interrupted'] = False
    write(journal, state)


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


def sample(folder, journal, state, root, side, batch, before, warmup=False, probe=None):
    # The caller supplies a snapshot taken immediately before scheduling this batch.
    plan = state['plan']
    if side == 'required':
        suites = dict(expand_required(plan))
    elif probe:
        name = probe['suite']
        suites = {name: dict(plan['suites'][name])}
        if 'command' in probe:
            suites[name]['command'] = command(probe['command'])
    else:
        suites = plan['suites']
    state['interrupted'] = True
    write(journal, state)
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
        write(journal, state)
        if row['interruption'] or row.get('error'):
            break
    if fingerprint(root, state) != before:
        raise ValueError('검증 중 프로젝트 입력 변경')
    return before


def measure(folder, journal, state, row, side, warmup=False, *, initial=False):
    root = Path(row[side])
    expected_tree = row['base' if side == 'before' else 'target']
    if not initial and fingerprint(root, state) != expected_tree:
        raise ValueError('회차 사이에 검증 입력이 바뀌었습니다.')
    batch = []
    row['runs'].append(batch)
    sample(folder, journal, state, root, side, batch, expected_tree, warmup)
    issue = problem(state['plan'], batch)
    if issue and not (side == 'before' and row['change']['goal'] == 'repair'):
        raise ValueError(issue)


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
    source = snapshot(project, state)
    if digest(source) != state['initial']:
        raise ValueError('다른 변경 감지: 원본을 복구하지 말고 작업을 중단하세요.')
    if args.before:
        if row:
            raise ValueError('이전 변경부터 판정하세요.')
        change = read(args.before)
        validate_change(plan, change)
        if change['id'] == 'raw' or (folder / change['id']).exists():
            raise ValueError('이미 사용한 변경 ID입니다.')
        root = Path(accepted(state)[-1]['after']) if accepted(state) else project
        if root != project and fingerprint(root, state) != expected(state):
            raise ValueError('기준 사본 변경')
        candidate = select_candidate(state, change, expected(state))
        row = dict(scope=plan['scope'], conditions=plan['conditions'], change=change, runs=[],
                   candidate=candidate, started=now(),
                   coverage=plan['coverage'], before=str(root), base=expected(state), revision=state['revision'],
                   decision='open', reason='변경 후 실행 대기')
        state['changes'].append(row)
        for i in range(change['warmups'] + 1):
            measure(folder, journal, state, row, 'before', i < change['warmups'], initial=i == 0)
        return
    if not row:
        raise ValueError('진행 중인 변경이 없습니다.')
    if row.get('broken'):
        raise ValueError('중단된 변경은 보류·기각만 가능합니다.')
    if any(run['tree'] == row['base'] and (run['code'] != 0 or run['interruption'] or run.get('error') or run['reused']
           or set(run['cases'].values()) != {'passed'}) for run in state['probes']) and row['change']['goal'] != 'repair':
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
        row['after'] = str(root)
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
        review = read(args.accept)
        validate_review(row['result'], review)
        regressions = {item['test'] for item in state['analysis']['defects']}
        if regressions & row['change'].get('reductions', {}).keys():
            raise ValueError('검출한 실제 결함의 회귀 검사를 줄일 수 없습니다.')
        if fingerprint(Path(row['after']), state) != row['target']:
            raise ValueError('대조 이후 사본 변경')
        row.update(review=review, decision='keep', reason='실행 원본과 조건별 직접 대조 확인. 최종 트리 확인 필요')


def check_suite(state, runs):
    plan = current_plan(state)
    if issue := problem(plan, runs):
        raise ValueError(issue)
    measured = summarize(runs)
    tests = measured['cases'].keys()
    if issues := minimum_issues(plan, measured['workload'], measured['cases']):
        raise ValueError('; '.join(issues))
    if any(t['test'] not in tests for t in state['analysis']['defects']
           if t['status'] in ('fixed', 'verified_in_trial')):
        raise ValueError('수정한 실제 결함의 회귀 검사가 빠졌습니다.')
    if any(not row['tests'] or not set(row['tests']) <= tests for row in plan['coverage'].values()):
        raise ValueError('최종 관찰 조건 누락')
    if not set(plan.get('protected', [])) <= tests:
        raise ValueError('필수 보호 시험 누락')
    if kept := accepted(state):
        expected_result = summarize(kept[-1]['runs'][-1])
        if any(expected_result[k] != measured[k] for k in ('cases', 'workload')):
            raise ValueError('최종 검사의 판정 또는 작업량 불일치')
    target = expected(state)
    if any(r['tree'] == target and (r['code'] != 0 or r.get('error') or r['interruption']
           or r['side'] != 'required' and (r['reused'] or any(v != 'passed' for v in r['cases'].values())))
           for r in records(state)):
        raise ValueError('같은 입력에서 첫 실패 또는 미실행을 재시도로 덮을 수 없습니다.')


def check_required(plan, gates, suite):
    steps = list(expand_required(plan))
    if [name for name, _ in steps] != [r['suite'] for r in gates]:
        raise ValueError('최종 필수 검사 누락')
    for (name, spec), row in zip(steps, gates):
        if row['command'] != spec['command'] or row['kind'] != spec['kind'] or row['format'] != spec.get('format'):
            raise ValueError(f'{name}: 필수 검사 실행 조건 변경')
        if issue := gate_issue(spec, row):
            raise ValueError(f'{name}: {issue}')
    for row in suite:
        inventory = row.get('inventory_hash')
        if inventory and not any(r.get('inventory_hash') == inventory
                                 and row['format'] in r.get('completion', {}).get('reports', {}) for r in gates):
            raise ValueError(f"{row['suite']}: 같은 규칙 목록에 대한 프로젝트 완료 판정이 필요합니다.")


def finish(folder, journal, state, project):
    if pending(state):
        raise ValueError('판정하지 않은 변경이 남았습니다.')
    target = expected(state)
    if fingerprint(project, state) != target:
        raise ValueError('최종 트리와 채택한 변경의 누적 지문 불일치')
    final = dict(tree=target, runs=[])
    state['finals'].append(final)
    batch = final['runs']
    sample(folder, journal, state, project, 'final', batch, target)
    check_suite(state, batch)
    offset = len(batch)
    if state['plan']['required']:
        sample(folder, journal, state, project, 'required', batch, target)
    check_required(state['plan'], batch[offset:], batch[:offset])
    budget(state, folder, final=True)
    pinned(folder, state)
    state.update(ready=True, status='최종 실행 통과 · --check로 적용 상태와 근거 대조 필요')


def check(folder, journal, state, project, active):
    verify(folder, state)
    if not state['ready']:
        return 1
    target = expected(state)
    final = state['finals'][-1]
    if final['tree'] != target or fingerprint(project, state) != target:
        raise ValueError('현재 프로젝트가 검증한 최종 트리와 다릅니다.')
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
            state = dict(version=VERSION, id=key, plan=plan, machine=environment(), revision=revision(project),
                         started=now(), sequence=0, cost=dict(snapshot_ms=0, snapshots=0, verify_ms=0),
                         changes=[], probes=[], finals=[], candidates=[], defects=[],
                         ready=False, complete=False, status='기준 고정')
            schedule(state, args)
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
        code = 0
        changed = bool(args.after or args.accept or args.reject or args.defer) and pending(state) is not None
        initial_count = len(state['changes'])
        state['status'] = '미완료: 최종 확인 필요'
        try:
            if args.resume:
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
                update_notes(state, read(args.notes))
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
                if r['code'] != 0 or r.get('error') or r['interruption'] or r['reused'] or set(r['cases'].values()) != {'passed'}:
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
            row['result'] = evaluate(dict(state['plan'], coverage=row['coverage']), row['change'], row['runs'])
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
    parser.add_argument('--seconds', type=int, default=21600)
    parser.add_argument('--reserve', type=int, default=300)
    try:
        return run(parser.parse_args(argv))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        print(f'maintenance: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
