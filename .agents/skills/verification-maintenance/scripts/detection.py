"""Carry a product repair's negative control forward independently of today's passing tests.

A guard never changes its `witnesses`. What the detector depends on follows every completed plan instead:

    paths, product    detector inputs, and the digest of everything else in the checkout that had the defect
    sources           paths that the repair was allowed to edit as product; they never become detector inputs
    declarations      [{paths, impact}] of each plan that added to the dependencies; absent while the first one suffices
    origin            identity of the first `product`, `paths` and `impact` after a proof has moved them on
    views             other (`paths`, `product`) pairs of the same defect, after scopes that proved it apart are merged

Only apply() moves a guard on, and only with a proof. Older guards without the last four fields stay readable.
"""

from comparison import check_outcomes
from evidence import digest, read
from replay import failures, replay_issue
from scope import command_files, covers, paths


def validate(plan):
    extra = paths(plan.get('verification', []), folders=True)
    for product in plan.get('permissions', {}).get('product', ()):
        if any(covers(name, product) or covers(product, name) for name in extra):
            raise ValueError('검출 근거 경로(verification)에 제품 수정 범위를 넣을 수 없습니다.')


def _identity(guard):
    return guard.get('origin') or digest([guard['product'], guard['paths'], guard['impact']])


def _declarations(guard):
    return guard.get('declarations') or [dict(paths=guard['paths'], impact=guard['impact'])]


def _join(declarations, added):
    """Add declarations, except one that only repeats what another already says about the same or more paths."""
    def repeats(one, other):
        return one['impact'] == other['impact'] and set(one['paths']) <= set(other['paths'])

    result = list(declarations)
    for item in added:
        if not any(repeats(item, known) for known in result):
            result = [known for known in result if not repeats(known, item)] + [item]
    return result


def _views(guard):
    return [dict(paths=guard['paths'], product=guard['product']), *guard.get('views', ())]


def _unite(key, one, other):
    """Join what two scopes know about the same defect. Neither may turn a product path of the other into a test."""
    sources = {*one.get('sources', ()), *other.get('sources', ())}
    for guard in (one, other):
        foreign = sources.difference(guard.get('sources', ()))
        if mixed := sorted(path for item in _declarations(guard) for path in item['paths']
                           if any(covers(source, path) for source in foreign)):
            raise ValueError(f'{key}: 통합할 범위마다 제품·검증 역할이 다른 경로입니다: {mixed}')
    views = _views(one)
    views += [view for view in _views(other) if view not in views]
    result = dict(one, declarations=_join(_declarations(one), _declarations(other)), origin=_identity(one))
    if sources:
        result['sources'] = sorted(sources)
    if len(views) > 1:
        result['views'] = views[1:]
    return result


def inherited(summaries, plan=None):
    """Reunite the guards of earlier runs. With today's `plan`, also refuse a role conflict before the run starts."""
    guards = {}
    for summary in summaries:
        for key, guard in summary.get('regression_guards', {}).items():
            if key not in guards:
                guards[key] = dict(guard, witnesses=guard['witnesses'].copy(), fingerprints=guard['fingerprints'].copy())
                continue
            # A split can send individual witnesses to different scopes. Reunite the obligations,
            # not the verdicts: two different detector versions require a new negative control.
            merged = guards[key]
            if _identity(merged) != _identity(guard):
                raise ValueError(f'{key}: 통합할 범위의 최초 결함 버전 또는 검증 경로가 다릅니다.')
            if any(merged.get(k) != guard.get(k) for k in ('product', 'paths', 'sources', 'declarations', 'views')):
                merged = guards[key] = _unite(key, merged, guard)
            for test, witness in guard['witnesses'].items():
                if merged['witnesses'].setdefault(test, witness) != witness:
                    raise ValueError(f'{key}: {test}의 최초 재현 근거가 다릅니다.')
                sha = guard['fingerprints'][test]
                if merged['fingerprints'].setdefault(test, sha) != sha:
                    merged['fingerprints'][test] = None
    if plan is not None:
        for key, guard in guards.items():
            _extend(key, plan, guard, ())
    return guards


def tests(guard):
    return {name for test, item in guard['witnesses'].items()
            for name in (test, item['replay'].get('regression', test))}


def _select(paths, sources, files):
    """Detector inputs among `files`. A product path wins unless a narrower entry names a detector inside it."""
    folders = tuple(path for path in paths if path.endswith('/'))
    exact = set(paths).difference(folders)
    found = {path: sha for path, sha in files.items() if path in exact or path.startswith(folders)}
    if not sources:
        return found

    def depth(entries, path):
        return max((len(entry) for entry in entries if covers(entry, path)), default=0)

    return {path: sha for path, sha in found.items() if depth(paths, path) > depth(sources, path)}


def _files(guard, files):
    return _select({path for item in _declarations(guard) for path in item['paths']}, guard.get('sources', ()), files)


def _without(files, verification):
    return {path: sha for path, sha in files.items() if path not in verification}


def _suites(test, witness):
    return {name.partition('::')[0] for name in (test, witness['replay'].get('regression', test))}


def _commands(plan, test, witness):
    return [witness['replay']['command'],
            *(plan['suites'][name]['command'] for name in _suites(test, witness) if name in plan['suites'])]


def _declare(plan, witnesses, sources, files):
    """What this plan says about the detectors: its verification paths, the files its commands name and their callers."""
    permissions = plan.get('permissions', {})
    product = {*sources, *permissions.get('product', ())}
    named = {path for test, witness in witnesses.items() for path in command_files(_commands(plan, test, witness), files)
             if not any(covers(entry, path) for entry in product)}
    return dict(paths=sorted(named.union(permissions.get('tests', ()), plan.get('verification', ()))),
                impact=plan.get('impact', {}))


def _extend(key, plan, guard, files):
    """Return a copy of the guard that also depends on what today's plan declares. The stored guard stays as it is."""
    sources = guard.get('sources')
    if sources is None:
        # An older guard did not record its product paths. Today's are known unless it already used them as tests.
        sources = [entry for entry in plan.get('permissions', {}).get('product', ())
                   if not any(covers(entry, path) or covers(path, entry) for path in guard['paths'])]
    if swapped := sorted({*plan.get('permissions', {}).get('tests', ()), *plan.get('verification', ())} & {*sources}):
        raise ValueError(f'{key}: 결함 당시의 제품 경로를 검증 경로로 바꿀 수 없습니다: {swapped}')
    known = _declarations(guard)
    joined = _join(known, [_declare(plan, guard['witnesses'], sources, files)])
    result = dict(guard)
    if sources:
        result['sources'] = sorted(sources)
    if joined != known:
        result['declarations'] = joined
    return result


def _depends(declarations, path, names):
    """Only a plan that names the callers of a path can make it irrelevant, and only if no other plan disagrees."""
    for item in declarations:
        callers = [suites for entry, suites in item['impact'].items() if covers(entry, path)]
        if (any(not names.isdisjoint(suites) for suites in callers)
                or not callers and any(covers(entry, path) for entry in item['paths'])):
            return True
    return False


def _fingerprints(plan, guard, files):
    # Commands that directly name a program or fixture always depend on it, even when the impact table forgot the caller.
    verification, declarations = _files(guard, files), _declarations(guard)
    result = {}
    for test, witness in guard['witnesses'].items():
        if files.get(witness['replay']['input']) != witness['input_sha']:
            raise ValueError(f'{test}: 결함 재현 입력이 달라졌습니다.')
        names = _suites(test, witness)
        if missing := names - plan['suites'].keys():
            raise ValueError(f'{test}: 회귀 묶음 누락: {sorted(missing)}')
        direct = command_files(_commands(plan, test, witness), verification)
        inputs = {p: sha for p, sha in verification.items() if p in direct or _depends(declarations, p, names)}
        result[test] = digest([inputs, {name: plan['suites'][name] for name in names}])
    return result


def create(state, row, before, after):
    """Freeze the counterexample and the product that had the defect. Later plans can only add detector inputs."""
    plan = state['plan']
    witnesses = {r['test']: r['witness'] for r in row['replays'] if r['side'] == 'before'}
    sources = sorted(plan['permissions']['product'])
    declared = _declare(plan, witnesses, sources, before)
    guard = dict(run=state['id'], change=row['change']['id'], witnesses=witnesses, sources=sources, **declared)
    guard['product'] = digest(_without(before, _files(guard, before)))
    guard['fingerprints'] = _fingerprints(plan, _extend(guard['run'] + '/' + guard['change'], plan, guard, after), after)
    return guard


def changes(state, files):
    """Yield (key, guard, changed fingerprints). The guard is a candidate that includes what today's plan adds."""
    for key, guard in state.get('regression_guards', {}).items():
        guard = _extend(key, state['plan'], guard, files)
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
    for key, item in mapping.items():
        if isinstance(item, dict) and item.keys() != {'red', 'origin'}:
            raise ValueError(f'{key}: 결함 사본은 경로 또는 red·origin 경로로 지정하세요.')
    return {k: _root(path, item['red'] if isinstance(item, dict) else item) for k, item in mapping.items()}


def _root(path, name):
    return (path.parent / name).resolve(strict=True)


def origin_roots(path):
    """Checkouts of the original defect without today's tests, from the same file. Call red_roots first."""
    if not path or path.is_dir():
        return {}
    return {key: _root(path, item['origin']) for key, item in read(path).items() if isinstance(item, dict)}


def _adopted(guard, red, origin):
    """Return the detector inputs that the defect version already had as other files, or None if `red` is not that version.

    A guard keeps only the digest of those files. Without `origin`, the digest can show that all added inputs are
    unchanged since the defect or that none of them existed, but not a mixture.
    """
    product, sources = _without(red, _files(guard, red)), guard.get('sources', ())
    known = red if origin is None else origin
    dependencies, unadded = _files(guard, known), origin is None and digest(product)
    for view in _views(guard):
        if unadded == view['product']:
            return set()
        before = _select(view['paths'], sources, known)
        if (digest(_without(known, before)) == view['product']
                and (origin is None or product == _without(origin, dependencies))):
            return dependencies.keys() - before.keys()
    return None


def prepare(key, guard, changed, red, files, origin=None):
    """Check the copies before any command runs. `guard` is the candidate of changes(), `origin` a file map like `red`."""
    verification, current = _files(guard, red), _files(guard, files)
    if verification != current:
        different = sorted(p for p in verification.keys() | current.keys() if verification.get(p) != current.get(p))
        raise ValueError(f'{key}: 결함 사본의 검증 파일이 현재와 다릅니다: {different[:3]} (총 {len(different)}개)')
    adopted = _adopted(guard, red, origin)
    paths = sorted({path for item in _declarations(guard) for path in item['paths']})
    if adopted is None:
        hint = ''
        if origin is not None:
            hint = ' origin은 최초 결함 버전 그대로여야 합니다.'
        elif any(view['paths'] != paths for view in _views(guard)):
            hint = ' 추가한 의존성이 결함 당시에도 있었다면 --red JSON에 {"red": 사본, "origin": 당시 원본}을 지정하세요.'
        raise ValueError(f'{key}: 결함 버전의 제품과 현재 검증 파일로 재확인해야 합니다.' + hint)
    if product := sorted(p for p in adopted if any(covers(source, p) for source in guard.get('sources', ()))):
        raise ValueError(f'{key}: 결함 당시의 제품 파일을 검증 파일로 바꿀 수 없습니다: {product}')
    return dict(id=key, tree=digest(red), fingerprints=changed, runs=[], replays=[], adopted=sorted(adopted),
                dependencies=dict(paths=paths, product=digest(_without(red, verification)),
                                  declarations=_declarations(guard)))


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
    """Move the guards on to what an accepted change or the final run proved. Nothing moves if any proof fails."""
    guards, plan = state.setdefault('regression_guards', {}), state['plan']
    proofs = owner.get('rechecks', ())
    for proof in proofs:
        verify(plan, guards[proof['id']], proof)
    extended = {key: _extend(key, plan, guard, ()) for key, guard in guards.items()}
    for proof in proofs:
        guard = extended[proof['id']]
        guard.update(origin=_identity(guard), fingerprints=guard['fingerprints'] | proof['fingerprints'],
                     **proof['dependencies'])
        guard.pop('views', None)
    guards.update(extended)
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
