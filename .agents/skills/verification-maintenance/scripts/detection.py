"""Carry a product repair's negative control forward independently of today's passing tests."""

from pathlib import Path

from comparison import check_outcomes
from evidence import digest, read
from replay import failures, replay_issue
from scope import covers, paths


def validate(plan):
    extra = paths(plan.get('verification', []), folders=True)
    for product in plan.get('permissions', {}).get('product', ()):
        if any(covers(name, product) or covers(product, name) for name in extra):
            raise ValueError('검출 근거 경로(verification)에 제품 수정 범위를 넣을 수 없습니다.')


def inherited(summaries):
    guards = {}
    for summary in summaries:
        for key, guard in summary.get('regression_guards', {}).items():
            if key not in guards:
                guards[key] = dict(guard, witnesses=guard['witnesses'].copy(), fingerprints=guard['fingerprints'].copy())
                continue
            # A split can send individual witnesses to different scopes. Reunite the obligations,
            # not the verdicts: two different detector versions require a new negative control.
            merged = guards[key]
            if any(merged[k] != guard[k] for k in ('product', 'paths', 'impact')):
                raise ValueError(f'{key}: 통합할 범위의 최초 결함 버전 또는 검증 경로가 다릅니다.')
            for test, witness in guard['witnesses'].items():
                if merged['witnesses'].setdefault(test, witness) != witness:
                    raise ValueError(f'{key}: {test}의 최초 재현 근거가 다릅니다.')
                sha = guard['fingerprints'][test]
                if merged['fingerprints'].setdefault(test, sha) != sha:
                    merged['fingerprints'][test] = None
    return guards


def tests(guard):
    return {name for test, item in guard['witnesses'].items()
            for name in (test, item['replay'].get('regression', test))}


def _files(guard, files):
    return {path: sha for path, sha in files.items() if any(covers(p, path) for p in guard['paths'])}


def _product(files, verification):
    return digest({p: sha for p, sha in files.items() if p not in verification})


def _suites(test, witness):
    return {name.partition('::')[0] for name in (test, witness['replay'].get('regression', test))}


def _fingerprints(plan, guard, files):
    # Only an explicit impact declaration can make an input irrelevant. Commands that directly name a
    # program or fixture always depend on it, even when the impact table forgot the caller.
    verification = _files(guard, files)
    impacts = {p: {s for entry, names in guard['impact'].items() if covers(entry, p) for s in names}
               for p in verification}
    result = {}
    for test, witness in guard['witnesses'].items():
        replay = witness['replay']
        if files.get(replay['input']) != witness['input_sha']:
            raise ValueError(f'{test}: 결함 재현 입력이 달라졌습니다.')
        names = _suites(test, witness)
        if missing := names - plan['suites'].keys():
            raise ValueError(f'{test}: 회귀 묶음 누락: {sorted(missing)}')
        suites = {name: plan['suites'][name] for name in names}
        direct = set(replay['command']).union(*(spec['command'] for spec in suites.values()))
        inputs = {p: sha for p, sha in verification.items() if not impacts[p] or impacts[p] & names or p in direct}
        result[test] = digest([inputs, suites])
    return result


def create(state, row, before, after):
    """Freeze roles and caller impact at the original defect, never at the optimization that needs proof."""
    plan = state['plan']
    permissions = plan['permissions']
    inputs = set(permissions.get('tests', ())) | set(plan.get('verification', ()))
    witnesses = {r['test']: r['witness'] for r in row['replays'] if r['side'] == 'before'}
    commands = [r['replay']['command'] for r in witnesses.values()]
    commands.extend(plan['suites'][s]['command'] for s in row['suites'])
    inputs.update(arg for command in commands for arg in command if arg in before
                  and not any(covers(p, arg) for p in permissions['product']))
    guard = dict(run=state['id'], change=row['change']['id'], witnesses=witnesses, paths=sorted(inputs),
                 impact=plan.get('impact', {}))
    guard['product'] = _product(before, _files(guard, before))
    guard['fingerprints'] = _fingerprints(plan, guard, after)
    return guard


def changes(state, files):
    for key, guard in state.get('regression_guards', {}).items():
        fingerprints = _fingerprints(state['plan'], guard, files)
        changed = {t: sha for t, sha in fingerprints.items() if guard['fingerprints'][t] != sha}
        if changed:
            yield key, guard, changed


def red_roots(path, keys):
    if not keys:
        if path:
            raise ValueError('재확인할 제품 반례가 없으므로 --red를 지정하지 않습니다.')
        return {}
    if not path:
        raise ValueError('검증 코드가 바뀌어 결함 사본(--red)이 필요합니다: ' + ', '.join(keys))
    if path.is_dir():
        if len(keys) != 1:
            raise ValueError('결함별 --red 경로를 JSON으로 지정하세요: ' + ', '.join(keys))
        return {keys[0]: path.resolve(strict=True)}
    mapping = read(path)
    if not isinstance(mapping, dict) or mapping.keys() != set(keys):
        raise ValueError('필요한 결함 사본과 --red 경로 목록이 다릅니다: ' + ', '.join(keys))
    return {k: (path.parent / Path(p)).resolve(strict=True) for k, p in mapping.items()}


def prepare(key, guard, changed, red, files):
    verification = _files(guard, red)
    if _product(red, verification) != guard['product'] or verification != _files(guard, files):
        raise ValueError(f'{key}: 결함 버전의 제품과 현재 검증 파일로 재확인해야 합니다.')
    return dict(id=key, tree=digest(red), fingerprints=changed, runs=[], replays=[])


def required(guard, proof):
    return {name for test in proof['fingerprints'] for name in _suites(test, guard['witnesses'][test])}


def verify(plan, guard, proof):
    """Both the dedicated replay and the full affected suites must still see the original violation."""
    key, tree = proof['id'], proof['tree']
    if [r['test'] for r in proof['replays']] != list(proof['fingerprints']):
        raise ValueError(f'{key}: 단독 재현 누락')
    runs = proof['runs']
    if [r['suite'] for r in runs] != [s for s in plan['suites'] if s in required(guard, proof)]:
        raise ValueError(f'{key}: 결함 사본 회귀 묶음 누락')
    for run in runs:
        if run['tree'] != tree or run['side'] != 'red' or check_outcomes(plan, run, repair=True):
            raise ValueError(f'{key}: 결함 사본의 묶음 실행 실패')
    detected = failures(runs)
    for entry in proof['replays']:
        test, run = entry['test'], entry['run']
        witness = guard['witnesses'][test]
        if (entry['witness'] != witness or run['tree'] != tree
                or replay_issue(test, witness['spec'], run, 'red')):
            raise ValueError(f'{key}: {test} 단독 재현에서 같은 반례를 검출하지 못했습니다.')
        replay = witness['replay']
        for name in {test, replay.get('regression', test)}:
            if detected.get(name) != replay['violation']:
                raise ValueError(f'{key}: {name} 묶음에서 같은 위반을 검출하지 못했습니다.')


def apply(state, owner):
    guards = state.setdefault('regression_guards', {})
    for proof in owner.get('rechecks', ()):
        guard = guards[proof['id']]
        verify(state['plan'], guard, proof)
        guard['fingerprints'].update(proof['fingerprints'])
    if guard := owner.get('new_guard'):
        guards[guard['run'] + '/' + guard['change']] = dict(guard, fingerprints=guard['fingerprints'].copy())


def previous_replays(state):
    """Run the positive control for a changed historical witness once, against the final checkout."""
    owners = [row for row in state['changes'] if row['decision'] == 'keep'] + state['finals'][-1:]
    changed = {}
    for owner in owners:
        for proof in owner.get('rechecks', ()):
            guard = state['regression_guards'][proof['id']]
            if guard['run'] != state['id']:
                for test in proof['fingerprints']:
                    changed[proof['id'], test] = guard['witnesses'][test]
    return changed.values()
