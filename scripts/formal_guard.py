"""Reject shrinkage of explicitly protected rules and required scenario tests between two coverage reports."""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path

if __package__:
    from .formal_contract import HIT_FIELDS, hit_counts, id_set as ids, minimum_rounds, mutation_changes, read, validate_minimums
    from .formal_mutations import detection_problem
else:
    from formal_contract import HIT_FIELDS, hit_counts, id_set as ids, minimum_rounds, mutation_changes, read, validate_minimums
    from formal_mutations import detection_problem


# Gaps and not_applicable share the lowest rank: reviewing a gap as not applicable is not a loss.
RANK = {'direct': 2, 'partial': 1, 'none': 0, 'unclassified': 0, 'not_applicable': 0}
AXES = ('설계', '구현')


def completion_pin(protection, guard):
    """A trusted job keeps the pin even if a change deletes both the list and the recipe option."""
    pin = os.environ.get('FORMAL_GUARD_SHA256')
    if not guard:
        if pin is not None or any(protection.values()):
            raise ValueError('보호 대상이 있는 완료 검사에는 --guard 기준 보고서가 필요합니다')
        return None
    if not pin or not re.fullmatch('[0-9a-f]{64}', pin):
        raise ValueError('FORMAL_GUARD_SHA256에 이전 채택 보고서의 소문자 SHA-256을 별도로 고정하세요')
    return pin


def _matching(pattern, expected, convert=str):
    def parse(text):
        if not re.fullmatch(pattern, text):
            raise argparse.ArgumentTypeError(f'{expected}: {text!r}')
        return convert(text)
    return parse


class _Once(argparse.Action):
    """A repeated option is an error instead of the last value silently winning."""

    def __call__(self, parser, namespace, value, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error(f'{option_string}: 한 번만 지정할 수 있습니다')
        setattr(namespace, self.dest, value)


class _EvidenceParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def add_completion_options(parser):
    """The single definition of completion options, shared by formal_evidence and the formal-verify command line.

    Only --serial may repeat, for distinct checks validated against the adopted catalog.
    """
    target = _matching('[A-Za-z_][A-Za-z0-9_-]*', 'just 타깃 이름이 필요합니다')
    parser.add_argument('--guard', action=_Once, help='이전 채택본의 보호 기준 보고서',
                        type=_matching(r'[A-Za-z0-9_./][A-Za-z0-9_./-]*', "영문·숫자·'_./-'로 쓴 경로가 필요합니다"))
    parser.add_argument('--scenario-target', action=_Once, type=target,
                        help='일반 시험을 실행해 지정한 경로에 결과를 쓰는 just 타깃')
    parser.add_argument('--mutation-target', action=_Once, type=target,
                        help='결함을 주입해 지정한 경로에 결과를 쓰는 just 타깃')
    parser.add_argument('--jobs', action=_Once, metavar='N', help='독립 검사 동시 실행 상한 (1~32, 기본 1)',
                        type=_matching('[1-9]|[12][0-9]|3[0-2]', '1~32의 정수가 필요합니다', int))
    parser.add_argument('--serial', action='append', metavar='ID', help='단독 실행할 필수 검사 ID (여러 ID는 반복)',
                        type=_matching(r'[\w./][\w./:-]*', '검사 ID가 필요합니다'))
    return parser


def parse_evidence(text):
    """Read a formal_evidence string. Raises ValueError and never prints or exits."""
    return add_completion_options(_EvidenceParser(add_help=False, allow_abbrev=False)).parse_args(text.split())


def mapping(value, where):
    if not isinstance(value, dict):
        raise ValueError(f'{where}: 객체가 필요합니다')
    return value


def load(report, where):
    """Read protection and the corresponding tables from a coverage report."""
    mapping(report, where)
    protection = mapping(report.get('protection', {'rules': [], 'scenarios': []}), f'{where}.protection')
    if protection.keys() - {'mutations'} != {'rules', 'scenarios'}:
        raise ValueError(f'{where}.protection: rules, scenarios와 선택적 mutations 배열이 필요합니다')
    rules = ids(protection['rules'], f'{where}.protection.rules')
    if any('/' in name for name in rules):
        raise ValueError(f'{where}.protection.rules: 경계조건이 아닌 규칙 ID를 지정하세요')
    tags = ids(protection['scenarios'], f'{where}.protection.scenarios')
    properties = mapping(report.get('properties'), f'{where}.properties')
    axes = tuple({key: mapping(axis.get(key), f'{where} {label}.{key}') for key in ('rules', 'boundaries', 'results')}
                 for label, axis in zip(AXES, (report, properties)))
    required = ids(protection.get('mutations', []), f'{where}.protection.mutations')
    mutations = mapping(report.get('mutations', {}), f'{where}.mutations')
    items = mapping(mutations.get('items', {}), f'{where}.mutations.items')
    protected = {}
    for key in sorted(required):
        item = mapping(items.get(key), f'{where}.mutations.{key}')
        for field in ('axis', 'target', 'check', 'expected', 'description', 'verdict'):
            if not isinstance(item.get(field), str) or not item[field].strip():
                raise ValueError(f'{where}.mutations.{key}.{field}: 보호할 변형 정보가 없습니다')
        minimum_rounds(key, item)
        protected[key] = item
    return rules, tags, axes, mapping(report.get('scenarios'), f'{where}.scenarios'), protected


def mapped_row(axis, key, where):
    """Return (row, linked check IDs), or None when the report has no such row."""
    table = axis['boundaries' if '/' in key else 'rules']
    if key not in table:
        return None
    row = mapping(table[key], f'{where} {key}')
    if not isinstance(row.get('coverage'), str) or row['coverage'] not in RANK:
        raise ValueError(f'{where} {key}: 알 수 없는 대응 수준')
    return row, ids(row.get('checks', []), f'{where} {key}.checks')


def linked_scenarios(design, key, where):
    """A boundary without its own scenario list inherits the parent rule's list."""
    parent = key.split('/')[0]
    rule = mapping(design['rules'].get(parent, {}), f'{where} {parent}')
    row = design['boundaries'][key] if '/' in key else rule
    return ids(row.get('scenarios', rule.get('scenarios', [])), f'{where} {key}.scenarios')


def scenario_entry(scenarios, tag, where):
    if tag not in scenarios:
        return None
    entry = mapping(scenarios[tag], f'{where} {tag}')
    mapping(entry.get('tests'), f'{where} {tag}.tests')
    return entry


def rule_regressions(rule, old, new):
    prefix = f'{rule}/'
    keys = [rule, *sorted({key for axis in (*old, *new) for key in axis['boundaries'] if key.startswith(prefix)})]
    found = []
    for key in keys:
        kind = '경계조건' if '/' in key else '규칙'
        for index, label in enumerate(AXES):
            name = f'{label} {kind} {key}'
            before = mapped_row(old[index], key, f'previous {label}')
            after = mapped_row(new[index], key, f'current {label}')
            if after is None:
                found.append(f'{name}: 삭제되었거나 현재 보고서에 없습니다')
                continue
            row, checks = after
            level = row['coverage']
            if before:
                previous_level = before[0]['coverage']
                if RANK[level] < RANK[previous_level]:
                    found.append(f'{name}: 대응 수준이 낮아졌습니다 ({previous_level} → {level})')
                if lost := before[1] - checks:
                    found.append(f'{name}: 이전에 연결한 검사가 사라졌습니다: {", ".join(sorted(lost))}')
                for check in sorted(before[1] & checks):
                    prior = mapping(before[0].get('bindings', {}), f'previous {key}.bindings').get(check, [])
                    latest = mapping(row.get('bindings', {}), f'current {key}.bindings').get(check, [])
                    if lost := ids(prior, check) - ids(latest, check):
                        found.append(f'{name}: {check}에서 연결한 시험·명제 삭제: {", ".join(sorted(lost))}')
                if index == 0:
                    if lost := (linked_scenarios(old[0], key, 'previous')
                                - linked_scenarios(new[0], key, 'current')):
                        found.append(f'{name}: 시나리오 연결이 줄었습니다: {", ".join(sorted(lost))}')
            if level == 'not_applicable':
                if not isinstance(row.get('note'), str) or not row['note'].strip():
                    found.append(f'{name}: not_applicable 사유(note)가 없습니다')
            elif level not in ('direct', 'partial') or not checks:
                found.append(f'{name}: 연결한 검사가 없습니다 ({level})')
            elif 'results' in new[index]:  # Catalog preflight has mappings but no execution evidence yet.
                states = {}
                for check in checks:
                    item = mapping(new[index]['results'].get(check, {}), check)
                    state = item.get('status', 'not_run')
                    if state == 'passed' and item.get('run', {}).get('origin') == 'previous':
                        state = 'previous'
                    states[check] = state
                if failed := [f'{check}={state}' for check, state in sorted(states.items()) if state != 'passed']:
                    found.append(f'{name}: 연결한 검사가 통과하지 않았습니다: {", ".join(failed)}')
    return found


def scenario_regressions(tag, old, new):
    before = scenario_entry(old, tag, 'previous')
    after = scenario_entry(new, tag, 'current')
    name = f'시나리오 {tag}'
    old_tests = before['tests'] if before else {}
    tests = after['tests'] if after else {}
    found = [] if after else [f'{name}: 삭제되었거나 현재 보고서에 없습니다']
    if lost := old_tests.keys() - tests.keys():
        found.append(f'{name}: 이전에 연결한 테스트가 사라졌습니다: {", ".join(sorted(lost))}')
    if after:
        failed = [f'{test}={state}' for test, state in sorted(tests.items()) if state != 'passed']
        status = after.get('test_status', 'not_reported')
        if not tests or failed or status != 'passed':
            details = failed if tests else ['연결한 테스트 없음']
            found.append(f'{name}: 필수 테스트가 통과하지 않았습니다 ({", ".join([f"test_status={status}", *details])})')
    return found


def _conditions(entry, tag):
    spec = mapping(entry.get('spec'), f'{tag}.spec')
    return {field: value for field, value in spec.items()
            if field not in ('시나리오 ID', '요구사항 ID', '화면 ID')}


def _review_result(review, payload, expected):
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    if not review:
        status = 'missing'
    elif review['change_hash'] != digest:
        status = 'stale'
    elif any(set(review.get(axis, {})) != set(names) for axis, names in expected.items()):
        status = 'incomplete'
    else:
        status = 'reviewed'
    return {'change_hash': digest, 'status': status, **expected}


def _rule_review(rule, previous, current, old, new, pending_tests):
    """Compare business content and opted-in check inputs, never execution times or review notes."""
    if rule not in old[0]['rules'] or rule not in new[0]['rules']:
        return None
    keys = [rule, *sorted(key for key in old[0]['boundaries'].keys() | new[0]['boundaries'].keys()
                          if key.startswith(f'{rule}/'))]

    def content(axes, report):
        rows = {}
        for key in keys:
            row = axes[0]['boundaries' if '/' in key else 'rules'].get(key)
            if row is None:
                rows[key] = None
                continue
            rows[key] = {field: row.get(field) for field in ('description', 'source', 'basis')}
            rows[key]['scenarios'] = sorted(linked_scenarios(axes[0], key, 'review'))
        specs = {}
        for tag in {tag for row in rows.values() if row for tag in row['scenarios']}:
            entry = mapping(report['scenarios'].get(tag), f'{tag}: 연결된 시나리오')
            specs[tag] = _conditions(entry, tag)
        return rows, specs

    before, old_specs = content(old, previous)
    after, new_specs = content(new, current)
    changed = [key for key in keys if before[key] != after[key]]
    tags = sorted(tag for tag in old_specs.keys() | new_specs.keys() if old_specs.get(tag) != new_specs.get(tag))
    checks, inputs = {}, {}
    for axis, prior, table in zip(('design', 'properties'), old, new):
        parent = mapping(table['rules'].get(rule), f'{rule}.{axis}')
        rows = [parent, *(table['boundaries'][key] for key in keys[1:] if key in table['boundaries'])]
        checks[axis] = sorted({check for row in rows for check in row.get('checks', [])})
        for check in checks[axis]:
            paths = current['check_policy'][check].get('review_inputs')
            if not paths:
                continue
            latest = table['results'].get(check, {}).get('run', {})
            if not latest or latest['origin'] == 'previous':
                continue  # A missing current pass already fails rule_regressions.
            prior_hash = prior['results'].get(check, {}).get('run', {}).get('review_hash')
            if prior_hash != latest.get('review_hash'):
                inputs[check] = [sorted(paths), prior_hash, latest.get('review_hash')]
    if not changed and not tags and not inputs:
        return None
    # The first protected rule for a shared change owns the ordinary test notes.
    # Hash the individual links too: two scenarios could swap tests without changing the union.
    linked_tests = {tag: pending_tests.pop(tag) for tag in tags if tag in pending_tests}
    if linked_tests:
        checks['tests'] = sorted({test for names in linked_tests.values() for test in names})
    payload = [rule, before, old_specs, after, new_specs, checks]
    if linked_tests:
        payload.append(linked_tests)
    if inputs:
        payload.append(inputs)
    review = _review_result(current.get('rule_reviews', {}).get(rule), payload, checks)
    return {**review, 'rows': changed, 'scenarios': tags, 'inputs': sorted(inputs)}


def _input_reviews(protected, old, new):
    """Advisory only: an input change is not proof of a changed business rule."""
    candidates = {}
    for axis, before, after in zip(('design', 'properties'), old, new):
        links = {}
        for table in ('rules', 'boundaries'):
            for key, row in after[table].items():
                rule = key.partition('/')[0]
                if rule in protected:
                    for check in row.get('checks', ()):
                        links.setdefault(check, set()).add(rule)
        for check in sorted(links.keys() & before['results'].keys() & after['results'].keys()):
            prior = mapping(mapping(before['results'][check], check).get('run', {}), f'{check}.run')
            latest = after['results'][check].get('run')
            if not prior or not latest or latest['origin'] == 'previous':
                continue
            # Old and external reports may only carry the broader execution fingerprint.
            field = 'sources_hash' if 'sources_hash' in prior and 'sources_hash' in latest else 'input_hash'
            if prior.get(field) != latest[field]:
                candidates[check] = {'axis': axis, 'rules': sorted(links[check]), 'basis': field}
    return candidates


def _structural_losses(previous, prior, current, new_axes):
    """Compare what is knowable before the first product command. Final reports also verify each verdict."""
    old_rules, old_tags, old_axes, old_scenarios, old_mutants = prior
    protection = current.get('protection', {})
    new_rules = set(protection.get('rules', ()))
    new_tags = set(protection.get('scenarios', ()))
    if not (old_rules or old_tags or old_mutants):
        raise ValueError('previous: 비어 있지 않은 보호 범위(protection)가 필요합니다')
    unknown = sorted(name for name in old_rules if any(name not in axis['rules'] for axis in old_axes))
    unknown += sorted(old_tags - old_scenarios.keys())
    if unknown:
        raise ValueError(f'previous.protection: 보고서에 없는 보호 ID: {", ".join(unknown)}')

    found = [f'규칙 {name}: 보호 목록(protection.rules)에서 제거되었습니다' for name in sorted(old_rules - new_rules)]
    found += [f'시나리오 {tag}: 보호 목록(protection.scenarios)에서 제거되었습니다' for tag in sorted(old_tags - new_tags)]
    for key in sorted(old_mutants.keys() - set(protection.get('mutations', ()))):
        found.append(f'변형 {key}: 필수 검출 목록에서 제거되었습니다')
    original = {'protection': previous['protection'], 'mutations': old_mutants,
                'check_policy': previous.get('check_policy', {})}
    scopes = ('formal', 'properties')
    for key, reason in mutation_changes(original, current, dict(zip(scopes, old_axes)), dict(zip(scopes, new_axes))):
        found.append(f'변형 {key}: {reason}')
    for name in sorted(old_rules | new_rules):
        found += rule_regressions(name, old_axes, new_axes)
    old_minimums = validate_minimums(previous.get('minimums', {}))
    new_minimums = validate_minimums(current.get('minimums', {}))
    old_policy = mapping(previous.get('check_policy', {}), 'previous.check_policy')
    new_policy = mapping(current.get('check_policy'), 'current.check_policy')
    if old_minimums or old_policy:
        protected = old_rules | new_rules
        checks = {check for axis in old_axes for table in ('rules', 'boundaries')
                  for key, row in axis[table].items() if key.split('/')[0] in protected
                  for check in row.get('checks', [])}
        for check in sorted(checks & old_policy.keys() & new_policy.keys()):
            before = mapping(old_policy[check], check)
            after = mapping(new_policy[check], check)
            if before.get('kind') != after.get('kind'):
                found.append(f'{check}: 검사 종류 변경 ({before.get("kind")} → {after.get("kind")})')
            for field, label in (('test_ids', '시험'), ('required_predicates', '명제'), ('review_inputs', '검토 입력')):
                if lost := ids(before.get(field, []), check) - ids(after.get(field, []), check):
                    found.append(f'{check}: 필수 {label} 삭제: {", ".join(sorted(lost))}')
            floors = [(field, before[field], after.get(field, {}))
                      for field, _ in HIT_FIELDS.values() if field in before]
            # Each test keeps its own floor: moving a class to another test removes the original one.
            field = 'required_test_classes'
            per_test = mapping(after.get(field, {}), f'{check}.{field}')
            floors += [(f'{field}.{test}', classes, per_test.get(test, {}))
                       for test, classes in sorted(mapping(before.get(field, {}), f'{check}.{field}').items())]
            for label, classes, limits in floors:
                original = hit_counts(classes, f'{check}.{label}', minimum=1)
                for key, minimum in sorted(original.items()):
                    if limits.get(key, 0) < minimum:
                        found.append(f'{check}: {label}.{key} 도달 하한 축소 ({minimum} → {limits.get(key, "삭제")})')
        for check in sorted(checks & old_minimums.keys()):
            for name, value in sorted(old_minimums[check].items()):
                limit = new_minimums.get(check, {}).get(name)
                if limit is None or limit < value:
                    found.append(f'{check}: {name} 최소 조건 축소 ({value} → {limit or "삭제"})')
    return found


def preflight(args, data, groups):
    protection = data.get('protection', {})
    pin = completion_pin(protection, args.guard)
    if pin:
        previous = read(Path(args.guard), expected_hash=pin)
        prior = load(previous, 'previous')
        problems = _structural_losses(previous, prior, data, (groups['formal'], groups['properties']))
        if problems:
            raise ValueError('보호 기준 사전 대조 실패:\n' + '\n'.join(problems))
    if protection.get('scenarios') and not args.scenario_target:
        raise ValueError('보호 시나리오에는 --scenario-target이 필요합니다')
    if protection.get('mutations') and not args.mutation_target:
        raise ValueError('보호 변형에는 --mutation-target이 필요합니다')


def regressions(previous, current):
    """Check both protected scopes, including reviews and outcomes unavailable at preflight."""
    prior = load(previous, 'previous')
    old_rules, old_tags, old_axes, old_scenarios, _ = prior
    new_rules, new_tags, new_axes, new_scenarios, new_mutants = load(current, 'current')
    catalog = {'protection': current.get('protection', {}), 'mutations': new_mutants,
               'minimums': current.get('minimums', {}), 'check_policy': current.get('check_policy', {})}
    found = _structural_losses(previous, prior, catalog, new_axes)
    for key, item in new_mutants.items():
        if problem := detection_problem(item):
            found.append(f'변형 {key}: {problem}')
    pending_tests = {}
    for tag in sorted((old_tags | new_tags) & old_scenarios.keys() & new_scenarios.keys()):
        before = scenario_entry(old_scenarios, tag, 'previous')
        after = scenario_entry(new_scenarios, tag, 'current')
        if _conditions(before, tag) != _conditions(after, tag):
            pending_tests[tag] = sorted(after['tests'])
    current['review_changes'] = {}
    for name in sorted(old_rules | new_rules):
        if change := _rule_review(name, previous, current, old_axes, new_axes, pending_tests):
            current['review_changes'][name] = change
            if change['status'] != 'reviewed':
                found.append(f"규칙 {name}: 변경 전후 검사별 재검토 근거가 필요합니다 ({change['status']})")
    current['review_candidates'] = _input_reviews(old_rules | new_rules, old_axes, new_axes)
    current['scenario_review_changes'] = {}
    for tag in sorted(old_tags | new_tags):
        found += scenario_regressions(tag, old_scenarios, new_scenarios)
    for tag, tests in pending_tests.items():
        before, after = _conditions(old_scenarios[tag], tag), _conditions(new_scenarios[tag], tag)
        review = _review_result(current.get('scenario_reviews', {}).get(tag),
                                [tag, before, after, tests], {'tests': tests})
        current['scenario_review_changes'][tag] = review
        if review['status'] != 'reviewed':
            found.append(f"시나리오 {tag}: 일반 시험별 재검토 근거가 필요합니다 ({review['status']})")
    return found
