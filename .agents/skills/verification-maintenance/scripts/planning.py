"""Draft a maintenance plan from reports that already exist. This only reads files; it never runs a command.

    from planning import draft
    draft(Path('.work/plan-source.json'))

The source lists finished reports and, optionally, the rule inventory and the ordinary test results:

    {"suites": {"price": {"layer": "unit", "format": "junit", "report": ".work/reports/junit.xml"},
                "rules": {"layer": "property", "format": "properties", "report": ".work/reports/formal/properties.json",
                          "command": ["just", "properties"], "result": ".work/reports/formal/properties.json"}},
     "inventory": "formal-coverage.json", "scenarios": ".work/reports/tests.json",
     "permissions": {"tests": ["tests/"]}, "impact": {"tests/": ["price", "rules"]}}

One runner receipt, a formal-coverage.json or its summary.json can also be the source itself. Paths start at the
current directory. The result has the fields of a plan and a `draft` section. Whatever the material does not state
stays null, and `draft.review` names it. A plan needs every null filled in and `draft` removed. `permissions`,
`impact` and `exceptions` are only copied. Left out, they allow no edit, no smaller selection and no other verdict than
a pass, so the review asks for them without a null. A partial link becomes two rows: what its checks observe, and an
untested `:remaining` row that keeps the run incomplete until someone describes and covers it or removes it.
"""

from collections import Counter
import hashlib
from pathlib import Path

from comparison import LAYERS, ids
from gates import RUNNER, command, identifier
from readers import FORMATS, decode, parse_results
from scope import validate_scope


LINKED = ('direct', 'partial')
# Reviewed decisions that a report cannot answer, with the question to ask when the source leaves them out.
DECISIONS = {
    'permissions': '수정할 시험·제품 경로, 제품 수정 승인과 보호 경로 입력. 생략하면 관찰만 허용',
    'impact': '경로마다 호출자까지 포함해 영향받는 묶음을 모두 입력. 생략하면 변경마다 전체 묶음 실행',
    'exceptions': '직접 통과가 아니어도 미리 인정할 검사별 판정과 근거 입력. 생략하면 모두 통과해야 함'}
SOURCE = {'scope', 'conditions', 'suites', 'required', 'inventory', 'scenarios', 'condition_approvals',
          'known_failures', *DECISIONS}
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
    if 'check_policy' in data:
        return {'inventory': path}
    if 'metrics' in data:
        kind = 'properties' if 'selection' in data else 'formal'
        return {'suites': {kind: {'layer': RUNNER[kind], 'format': kind, 'report': path}}}
    known(data, SOURCE, path)
    if not data.get('suites') and 'inventory' not in data:
        raise ValueError(f'{path}: 실행 결과(suites) 또는 규칙 목록(inventory)이 필요합니다')
    return data


class Draft:
    def __init__(self, source):
        self.suites, self.coverage, self.minimums, self.protected = {}, {}, {}, set()
        self.collected, self.reports, self.review = {}, {}, []
        self.targets = set()  # Scenarios and rules that the material names, whether or not anything checks them.
        self.source = source

    def note(self, field, reason, items=None):
        self.review.append({'field': field, 'reason': reason} | ({'items': items} if items else {}))

    def read_suites(self):
        for name, item in self.source.get('suites', {}).items():
            known(item, SUITE, identifier(name))
            kind, layer = item['format'], item['layer']
            if kind not in FORMATS or layer not in LAYERS or RUNNER.get(kind, layer) != layer:
                raise ValueError(f'{name}: 결과 형식 또는 검증 계층 확인 필요')
            if 'command' in item:
                command(item['command'])
            self.suites[name] = {'layer': layer, 'format': kind, 'command': item.get('command')}
            if 'result' in item:
                self.suites[name]['result'] = item['result']
            parsed = parse_results(kind, item['report'], Path.cwd())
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
        if regressions:
            row['regressions'] = regressions
            self.protected.update(regressions)
        self.coverage[key] = row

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
                        self.minimums[test] = floors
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
            if 'inventory_hash' in report and (report['revision'], report['inventory_hash']) != identity:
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
            key, names = f'{layer}:{tag}', sorted(names)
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
            if self.source.get(field) is None:
                self.note(field, reason)
        for field, reason in DECISIONS.items():
            if self.source.get(field) is None:
                self.note(field, reason)
        plan = {key: self.source.get(key) for key in ('scope', 'conditions')}
        plan.update({key: self.source[key] for key in ('condition_approvals', 'known_failures') if key in self.source})
        plan.update(suites=self.suites, required=self.source.get('required'), protected=sorted(self.protected),
                    coverage=self.coverage)
        if self.minimums:
            plan['minimums'] = self.minimums
        plan.update((field, self.source[field]) for field in DECISIONS if self.source.get(field) is not None)
        validate_scope(plan)
        return {'draft': {'reports': self.reports, 'review': self.review}, **plan}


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
