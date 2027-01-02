"""Draft a maintenance plan from material that already exists. This never runs a command of the project.

    from planning import draft
    draft(Path('.work/plan-source.json'))

The source lists finished reports and, optionally, the rule inventory and the ordinary test results:

    {"suites": {"price": {"layer": "unit", "format": "junit", "report": ".work/reports/junit.xml"},
                "rules": {"layer": "property", "format": "properties", "report": ".work/reports/formal/properties.json",
                          "command": ["just", "properties"], "result": ".work/reports/formal/properties.json"}},
     "inventory": "formal-coverage.json", "scenarios": ".work/reports/tests.json",
     "permissions": {"tests": ["tests/"]}, "impact": {"tests/": ["price", "rules"]}}

One runner receipt, a formal-coverage.json or its summary.json can also be the source itself. So can the journal of a
completed run, `.work/verification-maintenance/<run>.json`. In a source, `previous` names that journal, or the journals
of several scopes to merge, next to fresh reports, the current inventory and `changed` paths that Git cannot show:

    {"previous": ".work/verification-maintenance/night-01.json", "suites": {"price": {"report": ".work/new.xml"}}}

The previous plan supplies its suites, conditions as adopted at the end, protection, floors and required steps.
`draft.changes` lists what changed since then and the suites that it affects, `draft.replays` the counterexamples to
rerun, and the review starts with every difference. Approvals, permissions and exceptions of an earlier run are only
shown for a new decision. A report from before that run is not new evidence, and no earlier pass or review is copied.

Paths start at the current directory. The result has the fields of a plan and a `draft` section. Whatever the material does not state
stays null, and `draft.review` names it. A plan needs every null filled in and `draft` removed. `permissions`,
`impact` and `exceptions` are only copied. Left out, they allow no edit, no smaller selection and no other verdict than
a pass, so the review asks for them without a null. A partial link becomes two rows: what its checks observe, and an
untested `:remaining` row that keeps the run incomplete until someone describes and covers it or removes it.
"""

from collections import Counter
import hashlib
from pathlib import Path

from comparison import LAYERS, baseline_issues, facts, ids, short
from gates import RUNNER, command, expand_required, identifier
from previous import Completed, affected
from readers import FORMATS, decode, parse_results
from runtime import observe
from scope import covers, paths, validate_scope


LINKED = ('direct', 'partial')
# Reviewed decisions that a report cannot answer, with the question to ask when the source leaves them out.
DECISIONS = {
    'permissions': '수정할 시험·제품 경로, 제품 수정 승인과 보호 경로 입력. 생략하면 관찰만 허용',
    'impact': '경로마다 호출자까지 포함해 영향받는 묶음을 모두 입력. 생략하면 변경마다 전체 묶음 실행',
    'exceptions': '직접 통과가 아니어도 미리 인정할 검사별 판정과 근거 입력. 생략하면 모두 통과해야 함'}
# Answers that only a person can give. They are copied from the source, never from a previous run.
ANSWERS = ('condition_approvals', 'known_failures', 'scope_name', 'scope_approval', 'required_approvals',
           'required_replacements', 'purpose', 'verification')
SOURCE = {'scope', 'conditions', 'suites', 'required', 'inventory', 'scenarios', 'previous', 'changed', *ANSWERS,
          *DECISIONS}
# What a completed run hands on. Everything else in its plan was decided for that run alone.
CARRIED = {'scope', 'scope_name', 'conditions', 'suites', 'required', 'protected', 'coverage', 'minimums', 'impact',
           'verification'}
SUITE = {'layer', 'format', 'report', 'command', 'result'}
# Requirements of the rule inventory, named after the workload that has to meet them.
FLOORS = {'required_classes': 'class_hits', 'required_states': 'state_hits', 'required_test_classes': 'test_class_hits',
          'required_predicates': 'checked_predicates', 'test_ids': 'test_ids'}


def load(path):
    raw = Path(path).read_bytes()
    data = decode(raw.decode('utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError(f'{path}: JSON 객체가 필요합니다')
    return data, hashlib.sha256(raw).hexdigest()


def known(item, allowed, where):
    # A misspelled `inventory` would otherwise drop its protected rules without a word.
    if unknown := item.keys() - allowed:
        raise ValueError(f'{where}: 알 수 없는 항목: {sorted(unknown)}')


def sources(path):
    data, _ = load(path)
    if 'plan' in data and 'finals' in data:
        return {'previous': str(path)}
    if 'check_policy' in data:
        return {'inventory': path}
    if 'metrics' in data:
        kind = 'properties' if 'selection' in data else 'formal'
        return {'suites': {kind: {'layer': RUNNER[kind], 'format': kind, 'report': path}}}
    known(data, SOURCE, path)
    if not data.get('suites') and not data.keys() & {'inventory', 'previous'}:
        raise ValueError(f'{path}: 실행 결과(suites), 규칙 목록(inventory) 또는 이전 완료 저널(previous)이 필요합니다')
    return data


class Draft:
    def __init__(self, source):
        self.suites, self.coverage, self.minimums, self.protected = {}, {}, {}, set()
        self.collected, self.reports, self.review = {}, {}, []
        self.targets = set()  # Scenarios and rules that the material names, whether or not anything checks them.
        self.source = source
        # Filled only from completed runs.
        self.runs, self.carried, self.differences, self.conflicts = [], {}, [], {}
        self.results, self.replays, self.changed, self.fallback = {}, [], set(), None

    def note(self, field, reason, items=None):
        self.review.append({'field': field, 'reason': reason} | ({'items': items} if items else {}))

    def differ(self, field, reason, items=None):
        """A difference from a completed run. The review lists these before the questions of any other draft."""
        self.differences.append({'field': field, 'reason': reason} | ({'items': items} if items else {}))

    def value(self, field):
        """An explicit answer wins over what an earlier run used."""
        found = self.source.get(field)
        return self.carried.get(field) if found is None else found

    def read_previous(self):
        journals = self.source.get('previous')
        if journals is None:
            if 'changed' in self.source:
                raise ValueError('changed: 비교할 이전 완료 저널(previous)이 필요합니다')
            return
        root = Path.cwd().resolve()
        self.runs = [Completed(path, root) for path in ids(journals if isinstance(journals, list) else [journals])]
        purposes = {run.plan.get('purpose') or 'unknown' for run in self.runs}
        if len(purposes) != 1 or self.source.get('purpose', 'operation') not in purposes:
            raise ValueError('previous: 운영·연습·목적 미기록 이력을 섞을 수 없습니다. 연습은 purpose=exercise를 지정하세요.')
        scopes = [run.scope for run in self.runs]
        if not scopes or len(set(scopes)) != len(scopes):
            raise ValueError('previous: 범위마다 마지막 완료 저널 하나만 지정하세요')
        # The latest run comes last, so that its results stand for a suite that two scopes share.
        self.runs.sort(key=lambda run: run.finished)
        for run in self.runs:
            self.take(run)
        _, files = observe(root)
        self.changed.update(paths(self.source.get('changed', [])))
        for run in self.runs:
            self.compare_input(run, root, files)
        if gone := sorted(entry for entry in self.carried.get('impact', {}) if not any(covers(entry, p) for p in files)):
            self.differ('impact', '영향 범위에 적힌 경로가 지금은 없음: 옮긴 위치와 호출자 확인', gone)
        for run in self.runs:
            self.take_regressions(run, files)

        if len(self.runs) == 1:
            self.carried['scope'] = scopes[0]
            if 'scope_name' in self.runs[0].plan:
                self.carried['scope_name'] = self.runs[0].plan['scope_name']
        stated = {run.plan['conditions'] for run in self.runs}
        if len(stated) == 1 and all(run.same_machine for run in self.runs):
            self.carried['conditions'], = stated

    def take(self, run):
        def join(field, rows):
            target = self.carried.setdefault(field, {})
            for key, row in rows.items():
                if target.setdefault(key, row) != row:
                    raise ValueError(f'{field}.{key}: 합칠 범위마다 내용이 다릅니다. 이름이나 기준을 먼저 통일하세요')

        plan = run.plan
        join('suites', plan['suites'])
        for field in ('coverage', 'minimums', 'required'):
            join(field, plan.get(field, {}))
        for entry, suites in plan.get('impact', {}).items():
            known_suites = self.carried.setdefault('impact', {}).setdefault(entry, [])
            known_suites += [name for name in suites if name not in known_suites]
        if extra := [path for path in plan.get('verification', ()) if path not in self.carried.get('verification', ())]:
            self.carried['verification'] = [*self.carried.get('verification', ()), *extra]
        self.protected.update(plan.get('protected', ()))
        # The rows are shared, so that a guard added to a carried condition also reaches the plan.
        self.suites.update(self.carried['suites'])
        self.coverage.update(self.carried['coverage'])
        self.minimums.update(self.carried['minimums'])
        for result in run.final:
            name = result['suite']
            self.results[name], self.collected[name] = (run, result), result['cases']
            self.reports[name] = {'path': (run.folder / result['path']).relative_to(Path.cwd().resolve()).as_posix(),
                                  'run': run.id, 'cases': dict(Counter(result['cases'].values()))}
            if result.get('inventory_hash'):
                self.reports[name]['inventory_hash'] = result['inventory_hash']

        decided = {field: value for field, value in plan.items()
                   if field not in CARRIED and field != 'purpose' and value and self.source.get(field) is None}
        if decided:
            self.differ('approvals', f'{run.id}에서만 유효했던 결정(권한·예외·승인 등): 이어받지 않음. 필요하면 현재 근거로 다시 입력',
                        decided)
        if self.source.get('required') is not None:
            steps = {name for name, _ in expand_required({'required': self.source['required']})}
            if lost := sorted(name for name, _ in expand_required(plan) if name not in steps):
                self.differ('required', '이전 필수 단계가 이번 입력에 없음: 대체 단계나 제외 근거 필요', lost)
        elif 'required' not in run.record:
            self.differ('required', f'{run.id}은 필수 단계를 봉인하지 않은 이전 형식: 프로젝트의 필수 명령과 직접 대조')
        if run.problems:
            self.differ('coverage', '마지막 기록이 실패·오류·불안정인 시험: 이전 통과로 덮지 않고 먼저 관찰', run.problems)
        if unresolved := {key: f"{row['status']} · {row['test']} · {row['repro']}" for key, row in run.defects.items()
                          if row['status'] != 'fixed'}:
            self.differ('defects', '해결되지 않은 결함: 같은 재현부터 확인', unresolved)
        if run.deferrals:
            self.note('candidates', '보류한 후보: 입력이나 근거가 달라졌을 때만 다시 조사', run.deferrals)

    def compare_input(self, run, root, files):
        """List what changed since the run, and say which of its reviews no longer speak for this input."""
        changed = run.changed(root, files)
        reviewed = run.record['attestations'].keys()
        if unread := sorted(run.plan['coverage'].keys() - reviewed):
            self.note('coverage', f'{run.id}에서 단언을 직접 대조하지 않은 조건: 통과 기록만 있음', unread)
        if not run.same_machine:
            self.fallback = '실행 환경이 달라짐'
            self.differ('conditions', f'{run.id}과 실행 환경이 다름: 도구·동시성·캐시 조건을 다시 쓰고 전체 묶음 실행')
        if changed is None:
            self.fallback = '이전 입력과 다르지만 바뀐 경로를 확인할 수 없음'
            self.differ('impact', f'{run.id}의 입력과 다르지만 바뀐 경로를 찾을 수 없음: 전체 묶음 실행')
        elif changed:
            self.changed |= changed
            self.differ('impact', f'{run.id}의 기준 커밋 뒤로 바뀐 경로. 그때 커밋하지 않았다가 되돌린 파일은 나오지 않으므로 직접 확인',
                        sorted(changed))
        if reviewed and (changed is None or changed or not run.same_machine):
            self.differ('coverage', f'{run.id}의 직접 대조는 이전 입력의 근거: 현재 단언을 다시 대조', sorted(reviewed))

    def take_regressions(self, run, files):
        """Keep every repaired defect guarded, and offer its exact counterexample for a rerun."""
        stale, loose = [], []
        for witness in run.witnesses():
            replay = witness['replay']
            sha = files.get(replay['input'])
            state = 'missing' if sha is None else 'same' if sha == witness['input_sha'] else 'changed'
            if state != 'same':
                stale.append(f"{witness['test']}: {replay['input']} ({state})")
            self.replays.append({'test': witness['test'], 'input_state': state, **replay})
        for test, rules in run.regressions().items():
            self.protected.add(test)
            linked = [row for rule in rules if (row := self.coverage.get(rule)) and test in row['tests']]
            for row in linked:
                row['regressions'] = sorted({*row.get('regressions', ()), test})
            if not linked:
                loose.append(test)
        if stale:
            self.differ('replays', '반례 입력이 없거나 달라짐: 원래 입력을 복원해 같은 위반을 검출하는지 확인', stale)
        if loose:
            self.note('coverage', '보호는 유지하지만 원래 조건과 연결이 끊긴 회귀 시험', sorted(loose))

    def compare_report(self, name, report, parsed):
        """Whether a report is new evidence for a suite. Older files and changed inputs never pass for a fresh run."""
        path = Path(report)
        written = max(file.stat().st_mtime for file in ([path] if path.is_file() else path.glob('*.xml')))
        if name in self.results:
            run, result = self.results[name]
            if written <= run.finished:
                self.differ(f'suites.{name}', f'{run.id}보다 먼저 만든 보고서: 새 근거로 쓰지 않음', [str(report)])
                return False
            if issues := baseline_issues(result, parsed):
                self.differ(f'suites.{name}', f'{run.id}의 최종 실행과 검사 집합·판정·작업량이 다름', issues)
        if later := sorted(p for p in self.changed if Path(p).is_file() and Path(p).stat().st_mtime > written):
            self.differ(f'suites.{name}', '보고서를 만든 뒤에 바뀐 입력: 다시 실행', later)
        return True

    def compare_suite(self, name, item):
        """A fresh report may leave out what the earlier suite already says."""
        before = self.suites.get(name)
        if before is None:
            self.differ(f'suites.{name}', '이전 계획에 없던 묶음')
            return item
        for field in ('layer', 'format'):
            if item.get(field, before[field]) != before[field]:
                raise ValueError(f'{name}: 이전 묶음과 {field}이 다릅니다. 새 묶음 이름으로 추가하고 대응을 검토하세요')
        if changed := {field: [before.get(field), item[field]] for field in ('command', 'result')
                       if field in item and item[field] != before.get(field)}:
            self.differ(f'suites.{name}', '이전 실행과 명령이나 원본 위치가 다름', changed)
        return before | item

    def read_suites(self):
        for name, item in self.source.get('suites', {}).items():
            known(item, SUITE, identifier(name))
            if self.runs:
                item = self.compare_suite(name, item)
            kind, layer = item['format'], item['layer']
            if kind not in FORMATS or layer not in LAYERS or RUNNER.get(kind, layer) != layer:
                raise ValueError(f'{name}: 결과 형식 또는 검증 계층 확인 필요')
            if 'command' in item:
                command(item['command'])
            self.suites[name] = {'layer': layer, 'format': kind, 'command': item.get('command')}
            if 'result' in item:
                self.suites[name]['result'] = item['result']
            parsed = parse_results(kind, item['report'], Path.cwd())
            if self.runs and not self.compare_report(name, item['report'], parsed):
                continue
            self.collected[name] = cases = parsed['cases']
            self.reports[name] = {'path': str(item['report']), 'cases': dict(Counter(cases.values()))}
            if kind in RUNNER:
                receipt, _ = load(item['report'])
                self.reports[name].update({key: receipt[key] for key in ('revision', 'inventory_hash')})
            if parsed['reused']:
                self.note(f'suites.{name}', '재사용한 이전 결과 포함: 직접 실행으로 다시 확인')
            if unsettled := {test: status for test, status in cases.items() if status != 'passed'}:
                self.note(f'suites.{name}', '통과가 아닌 결과: 원인부터 확인', unsettled)

    def locate(self, kind, check):
        """The suite that owns a check of the rule inventory, or None when several could."""
        owners = [name for name, spec in self.suites.items() if spec['format'] == kind]
        found = [name for name in owners if check in self.collected[name]] or owners
        return f'{found[0]}::{check}' if len(found) == 1 else None

    def add(self, key, row, regressions):
        self.protected.update(regressions)
        if kept := self.carried.get('coverage', {}).get(key):
            # The adopted condition stays. What the current material says instead is for the review to settle.
            if changed := {field: [kept[field], row[field]] for field in ('scenario', 'layer', 'observe', 'tests')
                           if row[field] is not None and (
                               sorted(row[field]) != sorted(kept[field]) if field == 'tests' else row[field] != kept[field])}:
                self.conflicts[key] = changed
            if guards := {*kept.get('regressions', ()), *(test for test in regressions if test in kept['tests'])}:
                kept['regressions'] = sorted(guards)
            return
        if regressions:
            row['regressions'] = regressions
        self.coverage[key] = row

    def limit(self, test, floors):
        """Adopt the floors of the inventory, unless they would lower one that an earlier plan already holds."""
        kept = self.carried.get('minimums', {}).get(test)
        if kept is not None and kept != floors:
            self.conflicts[test] = {'minimums': [kept, floors]}
            offered = facts(floors)
            if any(short(path, offered.get(path), floor) for path, floor in facts(kept).items()):
                return
        self.minimums[test] = floors

    def link_rules(self, data, identity):
        """Copy the reviewed links. A check that merely ran is not linked to anything."""
        rows = list(mappings(data))
        for kind, layer in RUNNER.items():
            if any(links[kind].get('checks') for *_, links in rows) and not any(
                    spec['format'] == kind for spec in self.suites.values()):
                if kind in self.suites:
                    raise ValueError(f'{kind}: 규칙 목록의 검사와 다른 형식의 묶음 이름이 겹칩니다')
                self.suites[kind] = {'layer': layer, 'format': kind, 'command': None}
                self.collected[kind] = {}
        protection = data.get('protection', {})
        mutations = data.get('mutations', {})
        if 'properties' in data:
            mutations = mutations.get('items', {})
        guarded = set()
        for name in protection.get('mutations', ()):
            spec = mutations[name]
            guarded.add(('formal' if spec['axis'] == 'design' else spec['axis'], spec['target'], spec['check']))
        partial, unclassified, missing, ambiguous = [], [], set(), set()
        for key, description, tags, links in rows:
            self.targets.update(tags)
            for kind, link in links.items():
                level, checks = link['coverage'], ids(link.get('checks', []))
                if (level not in (*LINKED, 'none', 'unclassified', 'not_applicable')
                        or bool(checks) != (level in LINKED)):
                    raise ValueError(f'{key}: 대응 수준과 연결한 검사가 맞지 않습니다')
                where = f'{RUNNER[kind]}:{key}'
                if level == 'unclassified':
                    unclassified.append(where)
                if level in ('unclassified', 'not_applicable'):
                    continue
                observe = flat(description)
                if level == 'partial':
                    partial.append(where)
                    observe += f" (일부만 확인: {flat(link['note'])})"
                tests = {}
                for check in checks:
                    test = self.locate(kind, check)
                    if test is None:
                        ambiguous.add(check)
                        continue
                    tests[test] = check
                    if check not in self.collected[test.partition('::')[0]]:
                        missing.add(test)
                    if floors := minimums(data, check):
                        self.limit(test, floors)
                whole = key.partition('/')[0] in protection.get('rules', ())
                regressions = sorted(test for test, check in tests.items() if whole or (kind, key, check) in guarded)
                for tag in tags or [None]:
                    suffix = f'@{tag}' if tag else ''
                    row = {'scenario': tag or key, 'layer': RUNNER[kind]}
                    self.add(where + suffix, {**row, 'observe': observe, 'tests': sorted(tests)}, regressions)
                    if level == 'partial':
                        # The inventory says that something is missing, not what: a person has to name it.
                        self.add(f'{where}:remaining{suffix}', {**row, 'observe': None, 'tests': []}, [])
        for reason, items in (('일부 조건만 확인: remaining 행에 남은 관찰값을 쓰고 보강. 범위에서 빼기로 결정한 행만 삭제',
                               partial),
                              ('대응 미분류: 필요한 조건인지 결정하기 전에는 범위에 넣지 않음', unclassified),
                              ('연결한 검사의 실행 결과 없음: 먼저 실행하거나 연결 수정', sorted(missing)),
                              ('여러 묶음 중 어디에 속하는지 알 수 없어 연결하지 않은 검사', sorted(ambiguous))):
            if items:
                self.note('coverage', reason, items)
        for name, report in self.reports.items():
            if 'inventory_hash' in report and (
                    report.get('revision', identity[0]), report['inventory_hash']) != identity:
                self.note(f'suites.{name}', '다른 버전의 규칙 목록으로 실행한 결과: 현재 목록으로 다시 실행')

    def link_tests(self, tests, data):
        """Connect ordinary tests by the scenario tags of the project's own report, never by similar names."""
        index, linked, unknown, conflicts = {}, {}, [], []
        for suite, cases in self.collected.items():
            if self.suites[suite]['format'] not in RUNNER:
                for case, status in cases.items():
                    test = f'{suite}::{case}'
                    for name in (case, test):
                        index.setdefault(name, []).append((suite, test, status))
        for name, item in tests.items():
            tags, found = ids(item['scenarios']), index.get(name, ())
            self.targets.update(tags)
            if len(found) != 1:
                unknown.append(name)
                continue
            suite, test, status = found[0]
            if item['status'] != ('not_run' if status in ('skipped', 'error') else status):
                conflicts.append(test)
            for tag in tags:
                linked.setdefault((self.suites[suite]['layer'], tag), set()).add(test)
        scenarios = data.get('scenarios', {})
        protected = data.get('protection', {}).get('scenarios', ())
        undescribed = []
        for (layer, tag), names in sorted(linked.items()):
            if tag in protected:
                self.protected.update(names)
            # An earlier plan may have described the same scenario under its own key.
            key, names = f'{layer}:{tag}', sorted(names.difference(*(
                row['tests'] for row in self.carried.get('coverage', {}).values()
                if (row['scenario'], row['layer']) == (tag, layer))))
            if not names:
                continue
            expected = scenarios.get(tag, {}).get('spec', {}).get('기대 결과')
            if not expected:
                undescribed.append(key)
            self.add(key, {'scenario': tag, 'layer': layer, 'observe': flat(expected) if expected else None,
                           'tests': names}, names if tag in protected else [])
        for reason, items in (
                ('시험이 실제로 관찰하는 값과 결과 입력', undescribed),
                ('실행 결과에서 하나로 찾을 수 없어 연결하지 않은 시험', unknown),
                ('시나리오 보고서와 실행 결과의 판정이 다름', conflicts),
                ('일반 시험을 찾지 못한 보호 시나리오', sorted(set(protected) - {tag for _, tag in linked}))):
            if items:
                self.note('coverage', reason, items)

    def build(self):
        self.read_previous()
        self.read_suites()
        data, tests = {}, None
        if 'inventory' in self.source:
            data, digest = load(self.source['inventory'])
            self.link_rules(data, (data['revision'], data.get('inventory_hash', digest)))
            tests = data.get('test_results')
        if 'scenarios' in self.source:
            report, _ = load(self.source['scenarios'])
            tests = report['tests']
            if data and report['revision'] != data['revision']:
                self.note('coverage', '시나리오 보고서와 규칙 목록의 버전이 다름')
        self.link_tests(tests or {}, data)

        if self.conflicts:
            self.differ('coverage', '현재 자료와 다른 이전 조건이나 하한: 이전 값 → 현재 값', self.conflicts)
        if added := sorted(self.coverage.keys() - self.carried.get('coverage', self.coverage).keys()):
            self.differ('coverage', '이전 계획에 없던 조건', added)
        covered = {test for row in self.coverage.values() for test in row['tests']}
        reached = {row['scenario'] for row in self.coverage.values() if row['tests']}
        self.targets.update((row['scenario'] for row in self.coverage.values()), data.get('scenarios', ()),
                            data.get('scenario_exclusions', ()), data.get('protection', {}).get('scenarios', ()))
        if gaps := sorted(self.targets - reached):
            self.note('coverage', '연결한 검사가 없는 시나리오 또는 규칙', gaps)
        for suite, cases in self.collected.items():
            if loose := [test for case in cases if (test := f'{suite}::{case}') not in covered]:
                self.note('coverage', '어떤 조건에도 연결하지 않은 검사: 통과만으로 확인 범위에 넣지 않음', loose)
        if not self.protected:
            self.note('protected', '보호 기준이 없음: 줄이면 안 되는 회귀 검사를 직접 지정')
        for name, spec in self.suites.items():
            if spec['command'] is None:
                self.note(f'suites.{name}.command', '새 결과를 남기는 실행 명령 입력')
        for field, reason in (('scope', '이번에 맡길 기능 범위 입력'),
                              ('conditions', '도구 버전·입력·시드·탐색 한도·동시성·캐시 입력'),
                              ('required', '마지막에 실행할 필수 검사 입력. 없음을 확인했으면 {}')):
            if self.value(field) is None:
                self.note(field, reason)
        for field, reason in (('conditions', '이전 실행 조건을 옮김: 도구·입력·시드가 지금도 같은지 확인'),
                              ('required', '이전 필수 단계를 옮김: 현재 프로젝트의 필수 명령과 대조'),
                              ('impact', '이전 영향 범위를 옮김: 새 경로와 호출자가 빠지지 않았는지 대조')):
            if self.source.get(field) is None and field in self.carried:
                self.note(field, reason)
        for field, reason in DECISIONS.items():
            if self.value(field) is None:
                self.note(field, reason)
        plan = {key: self.value(key) for key in ('scope', 'conditions')}
        if predecessors := [run.scope for run in self.runs if run.scope != plan['scope']]:
            plan.update(scope_sources=predecessors, scope_approval=None)
            self.differ('scope_approval', '이전 범위를 바꾸거나 합침: 이어받을 범위와 승인 근거 입력', predecessors)
        plan.update((field, value) for field in ANSWERS if (value := self.value(field)) is not None)
        plan.update(suites=self.suites, required=self.value('required'), protected=sorted(self.protected),
                    coverage=self.coverage)
        if self.minimums:
            plan['minimums'] = self.minimums
        plan.update((field, value) for field in DECISIONS if (value := self.value(field)) is not None)
        validate_scope(plan)
        found = {'reports': self.reports}
        if self.runs:
            found.update(previous=[{'run': run.id, 'scope': run.scope, 'revision': run.state['revision'],
                                    'checked_at': run.state['checked_at']} for run in self.runs],
                         changes=self.scope_changes(plan), replays=self.replays)
        return {'draft': {**found, 'review': self.differences + self.review}, **plan}

    def scope_changes(self, plan):
        """Suites to look at first. The plan still holds all of them, and --finish runs them all."""
        suites, undeclared = affected(plan, self.changed)
        if undeclared:
            self.differ('impact', '영향 범위를 선언하지 않은 변경 경로: 호출자까지 적기 전에는 전체 묶음 실행', undeclared)
        fallback = self.fallback or (undeclared and '영향 범위를 선언하지 않은 경로가 있음') or None
        return {'paths': sorted(self.changed), 'suites': list(plan['suites']) if fallback else suites,
                'fallback': fallback}


def flat(value):
    return ' '.join(value.split())


def mappings(data):
    """Each rule and boundary with its scenarios and links, from formal-coverage.json or its summary.json."""
    if 'properties' in data:
        for group in ('rules', 'boundaries'):
            for key, row in data[group].items():
                parent = data['rules'][key.partition('/')[0]]
                yield key, row['description'], ids(row.get('scenarios', parent['scenarios'])), {
                    'formal': row, 'properties': data['properties'][group][key]}
        return
    for rule in data['rules']:
        for row in (rule, *rule.get('boundaries', ())):
            yield (rule['id'] if row is rule else f"{rule['id']}/{row['id']}", row['description'],
                   ids(row.get('scenarios', rule['scenarios'])),
                   {'formal': row, 'properties': row.get('properties', {'coverage': 'unclassified'})})


def minimums(data, check):
    """Only limits that the project adopted. A measured amount is not a limit that anyone chose."""
    policy = data['check_policy'][check]
    return data.get('minimums', {}).get(check, {}) | {
        measured: policy[name] for name, measured in FLOORS.items() if name in policy}


def draft(path):
    try:
        return Draft(sources(path)).build()
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError(f'{path}: 초안 자료의 항목이 없거나 형식이 다릅니다: {error!r}') from error
