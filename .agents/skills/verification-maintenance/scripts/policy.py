"""Keep what earlier runs required: final steps, protected conditions and open work, also when a scope changes its ID.

    plan['scope']                    identity of the history; it never changes for a better wording
    plan['scope_name']               how reports call it
    plan['scope_sources']            scopes that this one continues, splits or merges
    plan['scope_approval']           why it takes them over, or why it stays apart from a similar scope
    plan['required_replacements']    old step ID -> ID of the step that now answers for it
    plan['required_approvals']       old step ID -> reference that accepts its loss

An entry of the approval and replacement maps names an ID of the earlier plan. When two merged scopes used one ID for
different things, only '<scope>::<ID>' names one of them. plan['condition_approvals'] also accepts the loss of a defect
('defect:<ID>') or of one regression test of an earlier fix ('guard:<run>/<change>:<test>') that the plan cannot judge.

Everything is compared once, at the start, because the plan stays fixed. What a source still asks for is carried in
`owed` until a run of this scope completes; leaving scope_sources out of the next plan does not drop it.
"""

import re

from comparison import ids, text
from continuity import compare_conditions, condition_lines, condition_map
from evidence import digest, read
from gates import expand_required
from ledger import _archived, _read_index, cohort, history, purpose
from portfolio import PROBLEMS, rank_candidates


UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)
LABELS = {'required': '필수 단계', 'condition': '이전 범위의 조건', 'defect': '이전 범위의 결함',
          'guard': '이전 수정의 회귀 검사', 'scope': '범위'}
SHOWN = 3
UNSTARTED = dict(base=None, links=[], owed=[], inherited=[], warnings=[], changes=[])


def required_map(plan):
    """What each required step promises. Groups only order their steps, so they are left out."""
    return {name: dict(spec, tests=sorted(spec['tests'])) if 'tests' in spec else dict(spec)
            for name, spec in expand_required(plan)}


def validate(plan):
    """Check the fields of this module in a plan whose suites, coverage and required steps are already valid."""
    for field in ('scope_name', 'scope_approval'):
        if field in plan:
            text(plan[field])
    if 'scope_sources' in plan:
        sources = ids(plan['scope_sources'])
        if not sources or plan['scope'] in sources or 'scope_approval' not in plan:
            raise ValueError('scope_sources: 현재 범위가 아닌 이전 범위 ID와 연결 이유(scope_approval)가 필요합니다.')
    steps = {name for name, _ in expand_required(plan)}
    for field in ('required_approvals', 'required_replacements'):
        entries = plan.get(field, {})
        if not isinstance(entries, dict):
            raise ValueError(f'{field}: 이전 필수 단계 ID별 값이 필요합니다.')
        for key, value in entries.items():
            text(key)
            text(value)
            if field == 'required_replacements' and (value not in steps or key in steps):
                raise ValueError(f'{key} → {value}: 계획에서 빠진 이전 단계를 현재 필수 단계로 연결하세요.')


def _listed(names):
    names = sorted(names)
    return ', '.join(names[:SHOWN]) + (f' 외 {len(names) - SHOWN}개' if len(names) > SHOWN else '')


def _losses(before, after):
    """Why `after` does not answer for everything that `before` did. Another command may run the same named tests."""
    if before['kind'] == 'command':
        # The exit code is the whole verdict, so the command is all that says what was checked.
        return [] if before['command'] == after['command'] else [
            f"명령 {' '.join(before['command'])} → {' '.join(after['command'])} (종료 코드만으로 같은 책임인지 확인 불가)"]
    losses = []
    if before['kind'] != after['kind']:
        losses.append(f"판정 방식 {before['kind']} → {after['kind']}")
    elif before['format'] != after['format']:
        losses.append(f"결과 형식 {before['format']} → {after['format']}")
    if removed := set(before['tests']) - set(after.get('tests', ())):
        losses.append('필수 검사 제외 ' + _listed(removed))
    if before.get('completion') and not after.get('completion'):
        losses.append('프로젝트 완료 판정 해제')
    return losses


def compare_required(previous, current, approvals, replacements):
    """List how the steps of `current` differ from `previous`. The maps are keyed by the IDs of `previous`."""
    rows = []

    def report(key, kind, reason, loss=False, **detail):
        row = dict(id=key, kind=kind, blocked=loss and key not in approvals, reason=reason, **detail)
        if loss and key in approvals:
            row['approval'] = approvals[key]
        rows.append(row)

    for key, before in sorted(previous.items()):
        target = replacements.get(key, key)
        after = current.get(target)
        if after is None:
            report(key, 'dropped', '단계 삭제 · ' + (_listed(before['tests']) if 'tests' in before
                                                 else ' '.join(before['command'])), True)
            continue
        detail = {} if target == key else dict(replacement=target)
        prefix = '' if target == key else f'{target}(으)로 대체 · '
        if losses := _losses(before, after):
            report(key, 'weakened', prefix + ' · '.join(losses), True, **detail)
        elif target != key:
            report(key, 'replaced', prefix + '이전 판정 조건을 모두 포함', **detail)
        elif before['command'] != after['command']:
            report(key, 'rerouted', '실행 명령 변경 · 필수 검사와 판정 방식은 같음')
    return rows


def _legacy_steps(store, scope, run):
    """Read the steps that archives before version 4 left out from a journal whose summary its seal still covers.

    The seal never covered the plan, so this is weaker evidence than a sealed record. None means unknown.
    """
    try:
        journal = read(store / (run + '.json'))
        seal = read(store / 'history' / digest(scope) / (run + '.json'))['digest']
        version, plan = journal['version'], journal['plan']
        sealed = journal['summary'] if version == 1 else dict(
            version=version, id=run, scope=scope, complete=journal['complete'], summary=journal['summary'])
        if version not in (1, 2, 3) or journal['id'] != run or plan['scope'] != scope or seal != digest(sealed):
            return None
        return required_map(plan)
    except UNREADABLE:
        return None


def _adopted(store, scope, records, warnings):
    """Return what the latest complete run promised, or None. Say which part an older format never recorded."""
    complete = [record for record in reversed(records) if record['complete']]
    if not complete:
        return None
    latest = complete[0]
    base = dict(scope=scope, run=latest['id'], steps_run=None, required={},
                conditions=next((record['conditions'] for record in complete if 'conditions' in record), {}))
    if 'regression_guards' in latest:
        base['regression_guards'] = latest['regression_guards']
    where = f"{scope}/{latest['id']}"
    for record in complete:
        required = record['required'] if 'required' in record else _legacy_steps(store, scope, record['id'])
        if required is not None:
            base.update(steps_run=record['id'], required=required)
            if 'required' not in record:
                warnings.append(f"{scope}/{record['id']}: 필수 단계를 봉인하지 않은 이전 형식이라 저널의 계획과 비교함")
            break
    if base['steps_run'] is None:
        warnings.append(f'{where}: 필수 단계 기록이 없어 삭제·약화 여부 미확인')
    elif base['steps_run'] != latest['id']:
        warnings.append(f"{where}: 필수 단계 기록이 없어 이전 완료 실행 {base['steps_run']}과 비교함")
    if 'conditions' not in latest:
        warnings.append(f'{where}: 관찰 조건 기록이 없어 보호 조건의 변경 여부 일부 미확인')
    return base


def _latest_rows(records, group):
    return {row['id']: dict(at=record['started'], row=row) for record in records for row in record[group]}


def _connect(store, state, source, links, owed, warnings):
    """Add what `source` closed since it was last connected. Return its deferrals, which only this run records."""
    known = next((link for link in links if link['scope'] == source), None)
    records = cohort(history(store, source, None), state['plan'])
    if not records:
        raise ValueError(f'{source}: 이어받을 종료 기록이 없습니다. scope_sources의 범위 ID를 확인하세요.')
    fresh = [record for record in records if known is None or record['started'] > known['until']]
    if not fresh:
        return []
    last = fresh[-1]
    inherited = last.get('policy', {})
    if last.get('external'):
        state.setdefault('source_failures', []).append(last['external'])
    ancestors = {}
    for link in inherited.get('links', ()):
        ancestors |= link['ancestors'] | {link['scope']: link['until']}
    earlier = next((entry for entry in owed if entry['scope'] == source), None)
    base = _adopted(store, source, fresh, warnings) or earlier
    if base is None:
        warnings.append(f'{source}: 완료한 실행이 없어 이어받을 필수 단계와 보호 조건 미확인')
        base = dict(scope=source, run=None, steps_run=None, required={}, conditions={})
    pending = {item['row']['id']: item for item in earlier['pending']} if earlier else {}
    owed[:] = [entry for entry in owed if entry is not earlier]
    owed.append(dict(base, pending=list((pending | _latest_rows(fresh, 'defects')).values())))
    held = {(entry['scope'], entry['run']) for entry in owed}
    owed += [entry for entry in inherited.get('owed', ()) if (entry['scope'], entry['run']) not in held]
    links[:] = [link for link in links if link is not known]
    links.append(dict(scope=source, run=base['run'], until=last['started'], last=last['id'], linked=state['id'],
                      approval=state['plan']['scope_approval'], ancestors=ancestors))
    outcomes = {(record['environment'], row['test']): row['status'] for record in fresh for row in record['observations']}
    if failing := {test for (_, test), status in outcomes.items() if status in PROBLEMS}:
        warnings.append(f'{source}: 해소하지 않은 시험 실패 기록 {_listed(failing)}')
    rows = _latest_rows(fresh, 'candidates')
    return [dict({key: row[key] for key in ('id', 'kind', 'fingerprint', 'reason')}, status='defer',
                 repeats=row['count'] - 1, **({'basis': row['basis']} if row.get('basis') else {}),
                 **{key: value for key, value in rows[row['id']]['row'].items() if key == 'tests'})
            for row in rank_candidates(fresh)[1]]


def _defer(state, source, deferrals, prior, inherited):
    """Record the deferrals of `source` under IDs that do not hide another one in force."""
    held = {row['id']: row['fingerprint'] for row in [*(rank_candidates(prior)[1] if prior else ()), *state['candidates']]}
    for row in deferrals:
        name = row['id']
        if name in held and held[name] != row['fingerprint']:
            name = f'{name[:55]}-{digest(source)[:8]}'
        if held.setdefault(name, row['fingerprint']) == row['fingerprint'] and not any(
                item['id'] == name for item in state['candidates']):
            state['candidates'].append(dict(row, id=name))
            inherited.append(dict(group='candidates', id=name, scope=source, source_id=row['id'], run=state['id']))


def _covered(plan, tests):
    return {test.partition('::')[0] for test in tests} <= plan['suites'].keys()


def _witnesses(entry):
    return [(key, test, witness['replay'].get('regression', test))
            for key, guard in entry.get('regression_guards', {}).items() for test, witness in guard['witnesses'].items()]


def _omit_guards(plan, entry, approvals, report):
    """Keep every regression test of an earlier fix, except one that this plan has no suite for or an approval drops."""
    entry['omitted'] = []
    for key, test, regression in _witnesses(entry):
        name = f'guard:{key}:{test}'
        approved = name in approvals
        if approved or not _covered(plan, {test, regression}):
            entry['omitted'].append([key, test])
            report(entry, 'guard', dict(id=name, kind='dropped', blocked=not approved,
                                        reason='회귀 검사를 계획에서 제외 · ' + _listed({test, regression}),
                                        **({'approval': approvals[name]} if approved else {})))


def _place(state, owed, prior, approvals, inherited, report):
    """Move every defect that this plan can still judge into the run. The rest stays pending and needs an approval."""
    plan = state['plan']
    known = _latest_rows(prior, 'defects')
    renamed = {(row['scope'], row['source_id']): row['id'] for row in inherited if row['group'] == 'defects'}

    def identity(row):
        return row['test'], row['repro']

    for entry in owed:
        scope, pending = entry['scope'], []
        for item in entry['pending']:
            row, key = item['row'], 'defect:' + item['row']['id']
            tests = {row['test'], row.get('replay', {}).get('regression', row['test'])}
            approved = key in approvals(entry)
            if approved or not _covered(plan, tests):
                pending.append(item)
                report(entry, 'defect', dict(id=key, kind='dropped', blocked=not approved,
                                             reason='재발을 확인할 검사가 계획에 없음 · ' + _listed(tests),
                                             **({'approval': approvals(entry)[key]} if approved else {})))
                continue
            if tests & plan.get('exceptions', {}).keys():
                raise ValueError('실제 결함의 회귀 검사는 사전 제외할 수 없습니다.')
            name = renamed.get((scope, row['id']), row['id'])
            if name in known and identity(known[name]['row']) != identity(row):
                name = f"{scope}/{row['id']}"
            if name not in known or known[name]['at'] < item['at']:
                # A fix seen only in another scope's trial copy was never applied, so this run must not certify it.
                status = 'open' if row['status'] == 'verified_in_trial' else row['status']
                row = dict(row, id=name, status=status)
                state['defects'] = [old for old in state['defects'] if old['id'] != name] + [row]
                known[name] = dict(item, row=row)
            if (scope, item['row']['id']) not in renamed:
                renamed[scope, item['row']['id']] = name
                inherited.append(dict(group='defects', id=name, scope=scope, source_id=item['row']['id'], run=state['id']))
        entry['pending'] = pending


def _catalogued(folder, plan):
    """Return (scope, latest started, its last complete record or its latest one) without rebuilding its index."""
    index = _read_index(folder.with_name(folder.name + '.json'))
    records = [*index['records'], *([index['last']] if index['last'] else [])]
    unlisted = sorted((path for path in folder.glob('*.json') if path.stem not in index['runs']),
                      key=lambda path: path.stat().st_mtime_ns, reverse=True)
    if not records and not unlisted:
        return None
    scope = index['scope'] or read(unlisted[0])['scope']
    if digest(scope) != folder.name:
        raise ValueError('이력 폴더와 범위 ID가 다릅니다.')
    records = cohort(records, plan)
    target = plan.get('purpose') or 'unknown'
    for path in unlisted:
        record = _archived(path, scope)[0]
        if purpose(record) != target:
            continue
        records.append(record)
        if record['complete']:
            break
    if not records:
        return None
    records.sort(key=lambda record: (record['started'], record['id']))
    return scope, records[-1]['started'], next((r for r in reversed(records) if r['complete']), records[-1])


def _shared(required, conditions, record):
    """Describe what this plan and the record of another scope both answer for.

    A build or linter that every scope runs says nothing, so steps judged by their exit code are left out.
    """
    others = record['conditions'].values() if 'conditions' in record else [
        dict(row, protected=[], regressions=[], minimums={}) for row in record['coverage']]

    def scenarios(rows):
        return {f"{row['scenario']}({row['layer']})" for row in rows if row['scenario']}

    def tests(rows):
        return {test for row in rows for test in row['tests']}

    def guarded(rows):
        # Another suite name does not make it another protected test.
        return {f"{test.partition('::')[2]}({row['layer']})" for row in rows
                for test in {*row['protected'], *row['regressions'], *row['minimums']}}

    def steps(items):
        return {(row['kind'], row['format'], tuple(row['tests'])): name
                for name, row in items.items() if row['kind'] != 'command'}

    mine, theirs = steps(required), steps(record.get('required', {}))
    found = {label: collect(conditions.values()) & collect(others) for label, collect in (
        ('시나리오', scenarios), ('검사', tests), ('보호 검사', guarded))}
    found['필수 단계'] = {mine[key] for key in mine.keys() & theirs.keys()}
    return ' · '.join(f'같은 {label} {_listed(names)}' for label, names in found.items() if names)


def _overlaps(store, scope, links, required, conditions, warnings, plan):
    """List (scope, run, reason) of other scopes that look like an earlier name or a part of this new one."""
    skipped = {digest(name) for name in (scope, *(link['scope'] for link in links))}
    replaced, found = {}, []

    def follow(rows):
        for link in rows:
            for name, until in (link['ancestors'] | {link['scope']: link['until']}).items():
                replaced[name] = max(replaced.get(name, ''), until)

    follow(links)
    names = {path.stem for path in (store / 'history').glob('*') if re.fullmatch('[0-9a-f]{64}', path.stem)}
    for name in sorted(names - skipped):
        try:
            entry = _catalogued(store / 'history' / name, plan)
            reason = entry and _shared(required, conditions, entry[2])
        except UNREADABLE as error:
            warnings.append(f'다른 범위의 이력 {name[:12]}을 읽지 못해 겹치는지 미확인: {error}')
            continue
        if reason:
            other, started, record = entry
            found.append((other, started, record['id'], reason))
            follow(record.get('policy', {}).get('links', ()))
    # A scope that ended when another one took it over is represented by its successor.
    return sorted((other, run, reason) for other, started, run, reason in found if started > replaced.get(other, ''))


def _ambiguous(bases, field):
    seen, found = {}, set()
    for base in bases:
        for key, value in base[field].items():
            if seen.setdefault(key, value) != value:
                found.add(key)
    return found


def start(store, state, prior):
    """Fix in state['policy'] what this run owes. `prior` is ledger.history of its own scope, without this run.

    Open work of newly connected scopes joins state['defects'] and state['candidates'], where it is sealed as usual.
    """
    plan, scope = state['plan'], state['plan']['scope']
    prior = cohort(prior, plan)
    required, conditions = required_map(plan), condition_map(plan)
    last = prior[-1].get('policy', {}) if prior else {}
    links, owed, inherited = (list(last.get(key, ())) for key in ('links', 'owed', 'inherited'))
    warnings, changes = [], []
    own = _adopted(store, scope, prior, warnings)
    for source in plan.get('scope_sources', ()):
        _defer(state, source, _connect(store, state, source, links, owed, warnings), prior, inherited)
    owed = [dict(entry) for entry in owed]
    bases = [*([own] if own else []), *owed]
    defects = [{'defects': {item['row']['id']: (item['row']['test'], item['row']['repro']) for item in entry['pending']}}
               for entry in owed]
    split = {'required': _ambiguous(bases, 'required'), 'condition': _ambiguous(bases, 'conditions'),
             'defect': {'defect:' + key for key in _ambiguous(defects, 'defects')}, 'guard': set()}

    def named(field, base, target, keys):
        """Entries of plan[field] that speak about this base, keyed by its own IDs."""
        entries, found = plan.get(field, {}), {}
        for key in keys:
            full = f"{base['scope']}::{key}"
            if full in entries:
                found[key] = entries[full]
            elif key in entries and key not in split[target]:
                found[key] = entries[key]
        return found

    def report(base, target, row):
        if row['blocked']:
            key = f"{base['scope']}::{row['id']}" if row['id'] in split[target] else row['id']
            row['approve'] = dict(field='required_approvals' if target == 'required' else 'condition_approvals', key=key)
        changes.append(dict(row, target=target, scope=base['scope'],
                            run=base['steps_run'] if target == 'required' else base['run']))

    for base in bases:
        steps = base['required']
        for row in compare_required(steps, required, named('required_approvals', base, 'required', steps),
                                    named('required_replacements', base, 'required', steps)):
            report(base, 'required', row)
    for base in owed:
        approvals = named('condition_approvals', base, 'condition', base['conditions'])
        for row in compare_conditions(base['conditions'], conditions, approvals):
            if row['kind'] != 'added':
                reason = condition_lines([row])[0].partition(f" · {row['id']} · ")[2]
                report(base, 'condition', dict(row, reason=reason))
    _place(state, owed, prior, lambda entry: named(
        'condition_approvals', entry, 'defect', ['defect:' + item['row']['id'] for item in entry['pending']]),
        inherited, report)
    for entry in owed:
        keys = [f'guard:{key}:{test}' for key, test, _ in _witnesses(entry)]
        _omit_guards(plan, entry, named('condition_approvals', entry, 'guard', keys), report)
    if own and own['steps_run']:
        for key in sorted(required.keys() - own['required'].keys() - set(plan.get('required_replacements', {}).values())):
            report(own, 'required', dict(id=key, kind='added', blocked=False, reason='단계 추가'))
    if own is None:
        approval = plan.get('scope_approval')
        for other, run, reason in _overlaps(store, scope, links, required, conditions, warnings, plan):
            changes.append(dict(id='scope:' + other, kind='overlap', target='scope', scope=other, run=run,
                                blocked=approval is None, reason=reason,
                                **({'approval': approval} if approval else {'approve': dict(
                                    field='scope_sources 또는 scope_approval', key=other)})))
    before, name = prior[-1].get('scope_name') if prior else None, plan.get('scope_name', scope)
    if before and before != name:
        changes.append(dict(id='scope_name', kind='renamed', target='scope', scope=scope, run=prior[-1]['id'],
                            blocked=False, reason=f'표시 이름 {before} → {name}'))
    state['policy'] = dict(base=own and {key: own[key] for key in ('scope', 'run', 'steps_run')}, links=links,
                           owed=owed, inherited=inherited, warnings=warnings, changes=changes)


def sources(state):
    """Regression guards that earlier scopes still ask of this run. Their keys name a run and its change, and stay.

    `defects` and `candidates` repeat the rows that start() has already put into the state of this run.
    """
    policy, found = state['policy'], []
    for entry in policy['owed']:
        omitted = {(key, test) for key, test in entry['omitted']}
        added = {(row['group'], row['id']) for row in policy['inherited']
                 if row['scope'] == entry['scope'] and row['run'] == state['id']}
        item = dict(scope=entry['scope'], id=entry['run'],
                    **{group: [row for row in state[group] if (group, row['id']) in added]
                       for group in ('defects', 'candidates')})
        if 'regression_guards' in entry:
            guards = {}
            for key, guard in entry['regression_guards'].items():
                if kept := {test for test in guard['witnesses'] if (key, test) not in omitted}:
                    # Both maps are keyed by test and describe the same ones, so they shrink together.
                    guards[key] = guard | {field: {test: row for test, row in guard[field].items() if test in kept}
                                           for field in ('witnesses', 'fingerprints') if field in guard}
            item['regression_guards'] = guards
        found.append(item)
    return found


def summary(state):
    """Fields for the sealed summary. A complete run met every obligation, so it owes nothing to earlier scopes."""
    plan, policy = state['plan'], state.get('policy', UNSTARTED)
    return dict(scope_name=plan.get('scope_name', plan['scope']), required=required_map(plan),
                policy_changes=policy['changes'],
                policy=dict({key: policy[key] for key in ('base', 'links', 'inherited', 'warnings')},
                            owed=[] if state['complete'] else policy['owed']))


def guard(state):
    if blocked := [row['id'] for row in state['policy']['changes'] if row['blocked']]:
        raise ValueError('승인되지 않은 필수 단계 또는 이전 범위의 변경: ' + ', '.join(blocked))


def lines(state):
    policy = state['policy']
    yield '시작 시 필수 단계 비교 기준: ' + (policy['base'] and policy['base']['steps_run'] or '미측정')
    for link in policy['links']:
        yield (f"- 이전 범위 연결: {link['scope']} · 완료 기준 {link['run'] or '없음'} · 마지막 기록 {link['last']} · "
               f"연결한 실행 {link['linked']} · {link['approval']}")
    for row in policy['inherited']:
        label = '결함' if row['group'] == 'defects' else '보류'
        yield f"- 이어받은 {label}: {row['id']} ← {row['scope']}의 {row['source_id']} · 연결한 실행 {row['run']}"
    for row in policy['changes']:
        status = '**승인 필요**' if row['blocked'] else f"승인({row['approval']})" if 'approval' in row else '변경'
        name = row['id'] if row['target'] != 'scope' else row['scope']
        origin = f" · 기준 {row['scope']}/{row['run']}" if row['target'] in ('condition', 'defect', 'guard') else ''
        hint = f" · {row['approve']['field']}에 {row['approve']['key']} 지정" if row['blocked'] else ''
        yield f"- {status} · {LABELS[row['target']]} {name} · {row['reason']}{origin}{hint}"
    for warning in policy['warnings']:
        yield f'- 이력 확인 한계: {warning}'
