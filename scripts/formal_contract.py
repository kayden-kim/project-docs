"""Shared verification contracts. No CLI, Git workspace or report generation dependencies."""

import hashlib
import json
import math
import re
from collections import Counter
from datetime import datetime
from pathlib import Path


LEVELS = ('direct', 'partial', 'none', 'unclassified')
STATUSES = ('passed', 'failed', 'not_run')
RESULT_OPTIONS = {'reason', 'replay', 'test_ids', 'test_ns', 'tool_observations'}
SUBSYSTEM = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')
FORMAL = Path('tests/formal')
PROJECT_SKILLS = Path('.agents/skills')
REACH_FIELDS = {'depth': 'model', 'max_sequence': 'generated'}
MINIMUM_FIELDS = {'cases', 'depth_limit', 'sequence_limit', 'concurrency', *REACH_FIELDS}
CASE_TIMES = {'setup_ns', 'judge_ns'}
# setup_ns never includes input generation. generation_ns, like build and wait times, is absent if unmeasured.
WORK_TIMES = CASE_TIMES | {'generation_ns', 'build_ns', 'wait_ns'}
# Named measurements inside one check. They are not collected tests, and concurrent ones overlap.
CHILD_KINDS = ('test', 'scenario', 'build', 'wait')
REQUIRED_STAT = {'generated': 'cases', 'model': 'states', 'proof': 'proofs'}
HIT_FIELDS = {'generated': ('required_classes', 'class_hits'), 'model': ('required_states', 'state_hits')}


def design_target(subsystem, skill):
    """Group IDs, unlike paths, are shared by receipts, measurements and archived code reviews."""
    if subsystem is not None:
        if not SUBSYSTEM.fullmatch(subsystem):
            raise ValueError(f'잘못된 서브시스템 이름: {subsystem}')
        return f'verify-{subsystem}'
    if skill is not None and not skill.startswith('verify-'):
        raise ValueError(f'잘못된 설계 검증 묶음 ID: {skill}')
    return skill


def design_group(folder):
    if folder.parent.parts[-2:] == FORMAL.parts:
        return design_target(folder.name, None)
    if folder.parent.parts[-2:] == PROJECT_SKILLS.parts and folder.name.startswith('verify-'):
        return folder.name
    raise ValueError(f'잘못된 설계 검증 경로: {folder}')


def design_folders(root=Path('.'), *, registering=None, guides=None):
    """Discover owners even when a manifest went missing. Never choose between two owners."""
    base = root / FORMAL
    if (base / 'manifest.json').exists() or (base / 'coverage.json').exists():
        raise ValueError(f'{base}: manifest.json과 coverage.json은 서브시스템 폴더에 두세요')
    owners = {}

    def register(folder):
        name = design_group(folder)
        if name in owners and owners[name] != folder:
            raise ValueError(f'설계 검증 묶음 중복 {name}: {owners[name]} / {folder}')
        owners[name] = folder

    if registering is not None:
        register(registering)
    for folder in base.glob('*'):
        if folder.name in ('__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache', '.hypothesis'):
            if not any((folder / name).exists() for name in ('manifest.json', 'coverage.json')):
                continue
        if folder.is_dir():
            register(folder)
    for folder in (root / PROJECT_SKILLS).glob('verify-*'):
        if not folder.is_dir() or folder == registering:
            continue
        # An optional guide may be removed locally, leaving an empty directory next to the model.
        if not (folder / 'manifest.json').exists() and (
                folder.name in owners or (folder / 'SKILL.md').is_file()):
            if all(p.is_dir() or p.suffix == '.md' or p == folder / 'agents/openai.yaml'
                   for p in folder.rglob('*')):
                if guides is not None:
                    guides.add(folder)
                continue
        register(folder)
    return dict(sorted(owners.items()))


def unique_keys(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f'중복 키: {key}')
        data[key] = value
    return data


def _decode(path, raw):
    try:
        return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique_keys)
    except ValueError as error:
        raise ValueError(f'{path}: {error}') from error


def read(path, *, expected_hash=None):
    raw = path.read_bytes()
    if expected_hash is not None and hashlib.sha256(raw).hexdigest() != expected_hash:
        raise ValueError(f'{path}: 실행 결과 원본 지문 불일치')
    return _decode(path, raw)


def read_inventory(path):
    """Identify the exact bytes used to interpret the checks, not a second read of the path."""
    raw = path.read_bytes()
    return _decode(path, raw), hashlib.sha256(raw).hexdigest()


def fields(item, required, optional, where):
    if not isinstance(item, dict):
        raise ValueError(f'{where}: 객체가 필요합니다')
    missing = required - item.keys()
    unknown = item.keys() - required - optional
    if missing or unknown:
        raise ValueError(f'{where}: 누락 {sorted(missing)}, 알 수 없는 필드 {sorted(unknown)}')


def text(value, where):
    if not isinstance(value, str) or not value.strip() or value.strip() != value:
        raise ValueError(f'{where}: 앞뒤 공백 없는 문자열이 필요합니다')
    return value


def id_set(values, where):
    if not isinstance(values, list):
        raise ValueError(f'{where}: ID 배열이 필요합니다')
    ids = {text(value, where) for value in values}
    if len(ids) != len(values):
        raise ValueError(f'{where}: 중복 ID')
    return ids


def unique_ids(values, where):
    return sorted(id_set(values, where))


def serial_checks(values, required):
    """Validate against both axes before starting the first command of a completion run."""
    requested = id_set(values or [], '--serial')
    if unknown := requested.difference(*required.values()):
        raise ValueError(f'--serial: 필수 검사 목록에 없는 검사: {sorted(unknown)}')
    return requested


def inventory(data, implementation=False):
    fields(data, {'revision', 'rules', 'check_policy'},
           {'scenario_exclusions', 'protection', 'mutations', 'minimums', 'rule_reviews', 'scenario_reviews'}, '목록')
    text(data['revision'], 'revision')
    rows = {'rules': {}, 'boundaries': {}}

    def collect(items, parent=None):
        group = 'rules' if parent is None else 'boundaries'
        if not isinstance(items, list):
            raise ValueError(f'{parent or group}: {group}는 배열이어야 합니다')
        for index, item in enumerate(items):
            where = f'{parent or group}[{index}]'
            required = {'id', 'description', 'coverage'}
            optional = {'checks', 'bindings', 'note', 'properties', 'scenarios'}
            if parent is None:
                required.add('source')
                optional.update(('boundaries', 'basis'))
            fields(item, required, optional, where)
            for key in required:
                text(item[key], f'{where}.{key}')
            name = item['id']
            if '/' in name:
                raise ValueError(f'{where}: ID에는 /를 쓸 수 없습니다')
            key = name if parent is None else f'{parent}/{name}'
            if key in rows[group]:
                raise ValueError(f'중복 ID: {key}')
            original = item
            if implementation:
                item = original.get('properties', {'coverage': 'unclassified', 'note': '구현 대응 미분류'})
                fields(item, {'coverage'}, {'checks', 'bindings', 'note'}, f'{key}.properties')
            level = item['coverage']
            if level not in (*LEVELS, 'not_applicable'):
                raise ValueError(f'{key}: 알 수 없는 대응 수준')
            if level != 'direct' or 'note' in item:
                text(item.get('note'), f'{key}.note')
            checks = unique_ids(item.get('checks', []), f'{key}.checks')
            if bool(checks) != (level in ('direct', 'partial')):
                raise ValueError(f'{key}: 직접·부분 대응에만 비어 있지 않은 checks 배열이 필요합니다')
            row = {k: v for k, v in item.items() if k not in ('boundaries', 'checks', 'properties')}
            if not implementation:
                if parent is None:
                    row['scenarios'] = unique_ids(item.get('scenarios'), f'{key}.scenarios')
                    if not row['scenarios'] or 'basis' in item:
                        text(item.get('basis'), f'{key}.basis')
                elif 'scenarios' in item:
                    refs = unique_ids(item['scenarios'], f'{key}.scenarios')
                    if not refs or not set(refs).issubset(rows['rules'][parent]['scenarios']):
                        raise ValueError(f'{key}: 상위 규칙에 연결한 시나리오 중 하나 이상을 지정하세요')
                    row['scenarios'] = refs
            if checks:
                row['checks'] = checks
            if 'bindings' in item:
                bindings = item['bindings']
                fields(bindings, set(), set(checks), f'{key}.bindings')
                row['bindings'] = {}
                for check, names in bindings.items():
                    selected = unique_ids(names, f'{key}.bindings.{check}')
                    if not selected:
                        raise ValueError(f'{key}.bindings.{check}: 시험 또는 명제 ID가 필요합니다')
                    row['bindings'][check] = selected
            rows[group][key] = row
            if parent is None:
                collect(original.get('boundaries', []), key)

    collect(data['rules'])
    return rows


def _tool_observations(values, key):
    """One tool's facts, not declared cache modes, job limits, command lines or arbitrary environment data."""
    where = f'{key}.tool_observations'
    if isinstance(values, dict):
        for field in ('python_version', 'node_version', 'java_version'):
            if values.keys() == {field}:
                if re.fullmatch(r'v?[0-9][a-zA-Z0-9._+-]{0,79}', text(values[field], where)):
                    return
        for pair in ({'cargo_fresh', 'cargo_rebuilt'}, {'go_test_cached', 'go_test_ran'}):
            if values.keys() == pair and all(type(n) is int and n >= 0 for n in values.values()) and any(values.values()):
                return
    raise ValueError(f'{where}: 도구별 버전 또는 관측한 건수 쌍이 필요합니다')


def all_passed(items):
    """A submitted group is evidence only when nonempty and every member passed."""
    return bool(items) and all(isinstance(item, dict) and item.get('status') == 'passed' for item in items.values())


def checks_passed(summary):
    """A submitted normal run, independently of any protection delta."""
    tests = summary['test_results']
    axes = (summary, summary['properties'])
    return ((tests is None or all_passed(tests))
            and any(axis['results'] for axis in axes)
            and all(not axis['missing_results'] and (not axis['results'] or all_passed(axis['results']))
                    for axis in axes))


def normal_passed(summary):
    return (checks_passed(summary) and not summary['scenario_summary']['unreviewed']
            and not summary.get('mutations', {}).get('unmet'))


def workload_ms(workload):
    """Keep an unmeasured phase distinct from a measured zero."""
    return {name[:-2] + 'ms': workload[name] / 1_000_000 if name in workload else None
            for name in ('setup_ns', 'generation_ns', 'judge_ns', 'build_ns', 'wait_ns')}


def child_costs(workload):
    """Child measurements in milliseconds, or None when the check reported none."""
    if 'children' not in workload:
        return None
    return [{'kind': child['kind'], 'id': child['id'], 'duration_ms': child['duration_ns'] / 1_000_000,
             **({'count': child['count']} if 'count' in child else {})}
            for child in workload['children']]


def workload_volume(workload):
    """The work a run did, for comparing runs: no times, and children in any reporting order."""
    volume = {key: value for key, value in workload.items() if key not in WORK_TIMES}
    if 'children' in volume:
        volume['children'] = frozenset((child['kind'], child['id'], child.get('count'))
                                       for child in volume['children'])
    return volume


def validate_children(values, where):
    if not isinstance(values, list) or not values:
        raise ValueError(f'{where}: 비어 있지 않은 하위 측정 배열이 필요합니다')
    seen = set()
    for index, child in enumerate(values):
        place = f'{where}[{index}]'
        fields(child, {'kind', 'id', 'duration_ns'}, {'count'}, place)
        if child['kind'] not in CHILD_KINDS:
            raise ValueError(f'{place}.kind: {CHILD_KINDS} 중 하나여야 합니다')
        identity = child['kind'], text(child['id'], f'{place}.id')
        if identity in seen:
            raise ValueError(f'{place}: 중복된 하위 측정입니다: {identity[0]} {identity[1]}')
        seen.add(identity)
        for name in ('duration_ns', 'count'):
            if name in child and (type(child[name]) is not int or child[name] < 0):
                raise ValueError(f'{place}.{name}: 음수가 아닌 정수가 필요합니다')


def validate_counts(item, key):
    status = item['status']
    if status not in STATUSES:
        raise ValueError(f'{key}: status는 {STATUSES} 중 하나여야 합니다')
    collected, executed, skipped = (item[k] for k in ('collected', 'executed', 'skipped'))
    if any(type(n) is not int or n < 0 for n in (collected, executed, skipped)) or executed + skipped > collected:
        raise ValueError(f'{key}: 수집·실행·건너뛰기 건수가 올바르지 않습니다')
    if (status == 'passed' and (not executed or executed != collected)) or (status == 'failed' and not executed):
        raise ValueError(f'{key}: 검사 누락 또는 0건을 통과·반례로 보고할 수 없습니다')
    if status == 'not_run' or 'reason' in item:
        text(item.get('reason'), f'{key}.reason')
    if 'replay' in item:
        text(item['replay'], f'{key}.replay')
    if 'tool_observations' in item:
        _tool_observations(item['tool_observations'], key)
    if 'test_ids' in item:
        unique_ids(item['test_ids'], f'{key}.test_ids')
        if len(item['test_ids']) != collected:
            raise ValueError(f'{key}: 시험 ID 수와 수집 건수가 다릅니다')
    if 'test_ns' in item:
        durations = item['test_ns']
        if (not isinstance(durations, dict) or not durations or durations.keys() != set(item.get('test_ids', ()))
                or executed != collected or any(type(n) is not int or not 0 <= n < 2**63 for n in durations.values())):
            raise ValueError(f'{key}.test_ns: 실행한 모든 시험 ID와 음이 아닌 정수 나노초가 필요합니다')


def validate_minimums(minimums):
    if not isinstance(minimums, dict):
        raise ValueError('minimums: 검사 ID별 최소 조건이 필요합니다')
    for check, limits in minimums.items():
        text(check, 'minimums')
        fields(limits, set(), MINIMUM_FIELDS, f'minimums.{check}')
        if not limits or any(type(value) is not int or value < 1 for value in limits.values()):
            raise ValueError(f'minimums.{check}: 하나 이상의 양의 정수 하한이 필요합니다')
    return minimums


def hit_counts(values, where, *, minimum, total=None):
    if not isinstance(values, dict) or (minimum and not values):
        raise ValueError(f'{where}: 이름별 도달 건수가 필요합니다')
    for key, value in values.items():
        text(key, where)
        if type(value) is not int or value < minimum or (total is not None and value > total):
            raise ValueError(f'{where}.{key}: 도달 건수가 올바르지 않습니다')
    return values


def _validate_reviews(data, section, allowed, axes):
    reviews = data.get(section, {})
    fields(reviews, set(), allowed, section)
    for key, review in reviews.items():
        where = f'{section}.{key}'
        fields(review, {'change_hash', *axes}, {'tests'} if section == 'rule_reviews' else set(), where)
        if not re.fullmatch('[0-9a-f]{64}', text(review['change_hash'], f'{where}.change_hash')):
            raise ValueError(f'{where}: 소문자 SHA-256 지문이 필요합니다')
        for axis in review.keys() - {'change_hash'}:
            notes = review[axis]
            if not isinstance(notes, dict):
                raise ValueError(f'{where}.{axis}: ID별 대조 근거가 필요합니다')
            for name, note in notes.items():
                text(name, f'{where}.{axis}')
                text(note, f'{where}.{axis}.{name}')


def _bind_rows(groups, contracts, protected, mutation_checks, comparisons):
    """Resolve singletons once. A command with many assertions cannot choose a rule's witnesses for us."""
    for scope, tables in groups.items():
        for rows in tables.values():
            for key, row in rows.items():
                rule_protected = key.partition('/')[0] in protected
                targets = None if rule_protected else mutation_checks.get((scope, key))
                if not rule_protected:
                    if not targets and 'bindings' not in row:
                        continue
                    allowed = comparisons.get(key, set()) if scope == 'properties' else set()
                    if row.get('bindings', {}).keys() - (targets or set()) - allowed:
                        raise ValueError(f'{key}.bindings: 보호 규칙·경계조건, 필수 변형 또는 검출 비용 비교 검사에만 지정하세요')
                for check in row.get('checks', ()):
                    optional = not rule_protected and (not targets or check not in targets)
                    if optional and check not in row.get('bindings', {}):
                        continue
                    contract = contracts[check]
                    if rule_protected:
                        contract['protected'] = True
                    policy = contract['policy']
                    field = 'required_predicates' if policy['kind'] in ('model', 'proof') else 'test_ids'
                    names = policy.get(field, [])
                    selected = row.get('bindings', {}).get(check)
                    if selected:
                        if unknown := set(selected).difference(names):
                            raise ValueError(f'{key}.bindings.{check}: {field}에 없는 ID: {sorted(unknown)}')
                    elif len(names) == 1:
                        selected = row.setdefault('bindings', {})[check] = names
                    else:
                        contract.setdefault('unbound', []).append(key)
                        continue
                    if optional:
                        continue  # A comparison may identify its witness without making it a required check.
                    contract.setdefault('bindings', {})[key] = selected
                    if required := policy.get('required_test_classes'):
                        floors = {test: required[test] for test in selected if test in required}
                        if floors:
                            row.setdefault('binding_classes', {})[check] = floors


def minimum_rounds(key, spec):
    minimum = spec.get('min_rounds', 1)
    if type(minimum) is not int or minimum < 1:
        raise ValueError(f'{key}.min_rounds: 양의 정수가 필요합니다')
    return minimum


def validate_mutations(definitions, protected, axes, policy):
    """Check the same rule/check relationships at planning time and for standalone mutation reports."""
    if not isinstance(definitions, dict):
        raise ValueError('변이 목록: 변이 ID별 객체가 필요합니다')
    if missing := protected - definitions.keys():
        raise ValueError(f'protection.mutations: 등록하지 않은 변형: {sorted(missing)}')
    for key, spec in definitions.items():
        text(key, '변이 ID')
        fields(spec, {'axis', 'target', 'check', 'description', 'expected'}, {'unit_check', 'min_rounds'}, key)
        for name, value in spec.items():
            if name != 'min_rounds':
                text(value, f'{key}.{name}')
        if 'min_rounds' in spec:
            if key not in protected:
                raise ValueError(f'{key}.min_rounds: protection.mutations에 지정한 변형에만 사용할 수 있습니다')
            minimum_rounds(key, spec)
        axis, target, check = spec['axis'], spec['target'], spec['check']
        if axis not in axes:
            raise ValueError(f'{key}.axis: {tuple(axes)} 중 하나여야 합니다')
        rows = axes[axis]['boundaries' if '/' in target else 'rules']
        if target not in rows:
            raise ValueError(f'{key}: {axis} 목록에 없는 대상: {target}')
        if check not in rows[target].get('checks', ()):
            raise ValueError(f'{key}: {axis}의 {target}에 연결한 검사가 아닙니다: {check}')
        if 'unit_check' in spec:
            unit = spec['unit_check']
            if (axis != 'properties' or unit not in rows[target]['checks']
                    or policy[check]['kind'] != 'generated' or policy[unit]['kind'] != 'test'):
                raise ValueError(f'{key}: 같은 구현 대상에 연결한 generated 검사와 test 단위 검사가 필요합니다')


def mutation_changes(before, after, old_axes, new_axes):
    """Compare protected definitions and their resolved witnesses, even on otherwise unprotected rows."""
    old = set(before.get('protection', {}).get('mutations', ()))
    for key in sorted(old.intersection(after.get('protection', {}).get('mutations', ()))):
        prior, latest = before['mutations'][key], after['mutations'][key]
        changed = [field for field in ('axis', 'target', 'check', 'expected', 'description')
                   if prior[field] != latest[field]]
        if changed:
            yield key, f"필수 검출 조건 변경: {', '.join(changed)}"
        else:
            scope = 'formal' if prior['axis'] == 'design' else 'properties'
            target, check = prior['target'], prior['check']
            table = 'boundaries' if '/' in target else 'rules'
            old_row = old_axes[scope][table].get(target, {})
            new_row = new_axes[scope][table].get(target, {})
            witnesses = old_row.get('bindings', {}).get(check)
            if witnesses and id_set(witnesses, key) != id_set(new_row.get('bindings', {}).get(check, []), key):
                yield key, f'필수 검출 시험·명제 변경 ({check})'
            kind = before.get('check_policy', {}).get(check, {}).get('kind')
            if kind and kind != after.get('check_policy', {}).get(check, {}).get('kind'):
                yield key, f'{check}: 필수 검출 검사 종류 변경 ({kind})'
        high, low = minimum_rounds(key, prior), minimum_rounds(key, latest)
        if low < high:
            yield key, f'min_rounds 하한 축소 ({high} → {low})'


def catalog(data):
    """Derive required IDs from the reviewed rows, never from discovered commands."""
    groups = {scope: inventory(data, scope == 'properties') for scope in ('formal', 'properties')}
    checks = {scope: {key for rows in tables.values() for row in rows.values() for key in row.get('checks', [])}
              for scope, tables in groups.items()}
    if overlap := checks['formal'] & checks['properties']:
        raise ValueError(f'설계와 구현의 검사 ID 중복: {sorted(overlap)}')
    policy = data['check_policy']
    fields(policy, checks['formal'] | checks['properties'], set(), 'check_policy')
    for check, entry in policy.items():
        where = f'check_policy.{check}'
        fields(entry, {'kind'}, {'test_ids', 'required_classes', 'required_test_classes', 'required_states',
                                 'required_predicates', 'timeout_seconds', 'native_inputs', 'review_inputs'}, where)
        if 'timeout_seconds' in entry:
            limit = entry['timeout_seconds']
            if type(limit) is not int or not 1 <= limit <= 86400:
                raise ValueError(f'{where}.timeout_seconds: 1~86400 사이 정수 초를 지정하세요')
        if 'native_inputs' in entry:
            if check not in checks['properties'] or entry['native_inputs'] not in ('rust', 'node', 'go', 'junit'):
                raise ValueError(f'{where}.native_inputs: 구현 검사에 rust, node, go, junit 중 하나를 지정하세요')
        kinds = ('model', 'proof') if check in checks['formal'] else ('test', 'generated', 'proof')
        if entry['kind'] not in kinds:
            raise ValueError(f'{where}: 검사 종류는 {kinds} 중 하나여야 합니다')
        for kind, (field, _) in HIT_FIELDS.items():
            if field in entry:
                if kind != entry['kind']:
                    raise ValueError(f'{where}.{field}: {kind} 검사에만 지정할 수 있습니다')
                hit_counts(entry[field], f'{where}.{field}', minimum=1)
        if 'required_predicates' in entry:
            field = f'{where}.required_predicates'
            if entry['kind'] not in ('model', 'proof') or not unique_ids(entry['required_predicates'], field):
                raise ValueError(f'{field}: 모델·증명 검사에만 비어 있지 않은 명제 ID 목록을 지정하세요')
        if 'test_ids' in entry:
            if check not in checks['properties'] or not unique_ids(entry['test_ids'], f'{where}.test_ids'):
                raise ValueError(f'{where}: 구현 검사에만 비어 있지 않은 시험 ID 목록을 지정하세요')
        if 'required_test_classes' in entry:
            field = f'{where}.required_test_classes'
            required = entry['required_test_classes']
            if entry['kind'] != 'generated' or not isinstance(required, dict) or not required:
                raise ValueError(f'{field}: 생성 검사에만 시험 ID별 필수 분류를 지정할 수 있습니다')
            if unknown := required.keys() - set(entry.get('test_ids', [])):
                raise ValueError(f'{field}: test_ids에 등록하지 않은 시험: {sorted(unknown)}')
            for test, classes in required.items():
                hit_counts(classes, f'{field}.{test}', minimum=1)
    minimums = validate_minimums(data.get('minimums', {}))
    if unknown := minimums.keys() - policy.keys():
        raise ValueError(f'minimums: 규칙에 연결되지 않은 검사: {sorted(unknown)}')
    for check, limits in minimums.items():
        for field, kind in REACH_FIELDS.items():
            if field in limits and policy[check]['kind'] != kind:
                raise ValueError(f'minimums.{check}.{field}: {kind} 검사에만 지정할 수 있습니다')

    protection = data.get('protection', {'rules': [], 'scenarios': []})
    fields(protection, {'rules', 'scenarios'}, {'mutations'}, 'protection')
    protected = set(unique_ids(protection['rules'], 'protection.rules'))
    if missing := protected - groups['properties']['rules'].keys():
        raise ValueError(f'protection.rules: 현재 목록에 없는 보호 대상: {sorted(missing)}')
    tags = set(unique_ids(protection['scenarios'], 'protection.scenarios'))
    _validate_reviews(data, 'rule_reviews', protected, ('design', 'properties'))
    _validate_reviews(data, 'scenario_reviews', tags, ('tests',))
    contracts = {check: {'policy': entry, 'minimums': minimums.get(check, {})}
                 for check, entry in policy.items()}
    # Mutation protection needs the target's witnesses, not every check on the parent rule.
    definitions = data.get('mutations', {})
    mandatory = id_set(protection.get('mutations', []), 'protection.mutations')
    validate_mutations(definitions, mandatory, {'design': groups['formal'], 'properties': groups['properties']}, policy)
    mutation_checks, comparisons = {}, {}
    for name, spec in definitions.items():
        scope = 'formal' if spec['axis'] == 'design' else 'properties'
        target = spec['target']
        linked = {spec['check']}
        if 'unit_check' in spec:
            linked.add(spec['unit_check'])
            comparisons.setdefault(target, set()).update(linked)
        if name in mandatory:
            mutation_checks.setdefault((scope, target), set()).update(linked)
    _bind_rows(groups, contracts, protected, mutation_checks, comparisons)
    for check, entry in policy.items():
        if 'review_inputs' in entry:
            where = f'check_policy.{check}.review_inputs'
            paths = id_set(entry['review_inputs'], where)
            if not paths or not contracts[check].get('protected'):
                raise ValueError(f'{where}: 보호 규칙에 연결한 검사의 파일을 하나 이상 지정하세요')
            for path in paths:
                if (path == 'formal-coverage.json' or '\\' in path or ':' in path
                        or any(part in ('', '.', '..') for part in path.split('/'))):
                    raise ValueError(f'{where}: 규칙 목록 이외의 저장소 상대 경로가 필요합니다: {path}')
    return groups, checks, contracts


def hit_shortfall(required, measured, where):
    for key, minimum in required.items():
        count = measured.get(key)
        if count is None:
            return f'{where}.{key}: 필수 도달 건수 누락'
        if count < minimum:
            return f'{where}.{key}: 필수 도달 건수 미달 ({count} < {minimum})'
    return ''


def policy_problem(contract):
    """Requirements knowable before execution; use the same verdict in migration and at runtime."""
    policy = contract.get('policy', {})
    kind = policy.get('kind')
    protected = contract.get('protected') or contract.get('unbound')
    if (kind == 'proof' or (kind == 'model' and protected)) and not policy.get('required_predicates'):
        return '모든 증명과 보호 모델에는 required_predicates와 명제별 실행 근거가 필요합니다'
    if protected and kind in ('test', 'generated') and not policy.get('test_ids'):
        return '보호 규칙의 고정·생성 시험 또는 여러 생성 시험에는 전체 test_ids를 등록해야 합니다'
    if contract.get('unbound'):
        return f'bindings: 보호 규칙·경계조건별 시험 또는 명제 선택 누락: {sorted(contract["unbound"])}'
    return ''


def pass_problem(item, workload, contract):
    policy = contract.get('policy', {})
    required = REQUIRED_STAT.get(policy.get('kind'))
    if required and required not in workload:
        return f'{required}: {policy["kind"]} 필수 통계 누락'
    for name in REQUIRED_STAT.values():
        if workload.get(name) == 0:
            return f'{name}: 실제 검사 0건'
    if 'required_predicates' in policy:
        missing = set(policy['required_predicates']).difference(workload.get('checked_predicates', []))
        if missing:
            return f'checked_predicates: 필수 명제 검사 근거 누락: {sorted(missing)}'
    if 'test_ids' in policy:
        actual = item.get('test_ids', [])
        if not actual:
            return '필수 시험 ID 목록 누락'
        expected, found = set(policy['test_ids']), set(actual)
        if expected != found:
            return f'시험 ID 불일치: 누락 {sorted(expected - found)}, 미등록 {sorted(found - expected)}'
    elif policy.get('kind') == 'generated' and item['collected'] > 1:
        return '여러 생성 시험에는 전체 test_ids를 등록해야 합니다'
    if problem := policy_problem(contract):
        return problem
    counts = workload.get('test_cases')
    if policy.get('kind') == 'generated' and item['collected'] > 1 and not counts:
        return 'test_cases: 필수 생성 시험별 판정 건수 누락'
    if counts is not None:
        if counts.keys() != set(item.get('test_ids', [])):
            return 'test_cases: 시험 ID와 판정 건수 목록 불일치'
        if empty := sorted(key for key, count in counts.items() if not count):
            return f'test_cases: 실제 판정 0건: {empty}'
    for field, measured in HIT_FIELDS.values():
        if problem := hit_shortfall(policy.get(field, {}), workload.get(measured, {}), measured):
            return problem
    for test, required in policy.get('required_test_classes', {}).items():
        measured = workload.get('test_class_hits', {}).get(test, {})
        if problem := hit_shortfall(required, measured, f'test_class_hits.{test}'):
            return problem
    for name, minimum in contract.get('minimums', {}).items():
        if name not in workload:
            return f'{name}: 필수 통계 누락 (최소 {minimum})'
        if workload[name] < minimum:
            return f'{name}: 최소 조건 미달 ({workload[name]} < {minimum})'
    return ''


def validate_workload(data, key):
    fields(data, set(), MINIMUM_FIELDS | WORK_TIMES | {
        'states', 'proofs', 'bounds', 'class_hits', 'state_hits',
        'rejected', 'test_cases', 'test_class_hits', 'checked_predicates', 'children'}, f'{key}.workload')
    if not data:
        raise ValueError(f'{key}: 빈 탐색 통계입니다')
    for name, value in data.items():
        if name == 'test_cases':
            hit_counts(value, f'{key}.test_cases', minimum=0)
            if not value or sum(value.values()) != data.get('cases'):
                raise ValueError(f'{key}: test_cases의 합과 실제 cases가 다릅니다')
        elif name in ('class_hits', 'state_hits'):
            total = data.get('cases' if name == 'class_hits' else 'states')
            if type(total) is not int:
                raise ValueError(f'{key}.{name}: 전체 사례 또는 상태 수가 필요합니다')
            hit_counts(value, f'{key}.{name}', minimum=0, total=total)
        elif name == 'checked_predicates':
            names = unique_ids(value, f'{key}.checked_predicates')
            if 'proofs' in data:
                if len(names) != data['proofs']:
                    raise ValueError(f'{key}.checked_predicates: 증명 건수와 증명한 명제 수가 다릅니다')
            elif 'states' not in data:
                raise ValueError(f'{key}.checked_predicates: 상태 수 또는 증명 건수가 필요합니다')
        elif name == 'bounds':
            text(value, f'{key}.bounds')
        elif name == 'test_class_hits':
            continue  # Checked below, against the counts it must agree with.
        elif name == 'children':
            validate_children(value, f'{key}.workload.children')
        elif type(value) is not int or value < 0:
            raise ValueError(f'{key}.{name}: 음수가 아닌 정수가 필요합니다')
    if 'test_class_hits' in data:
        if 'test_cases' not in data or 'class_hits' not in data:
            raise ValueError(f'{key}: test_class_hits에는 test_cases와 class_hits가 필요합니다')
        per_test, cases = data['test_class_hits'], data['test_cases']
        if not isinstance(per_test, dict) or per_test.keys() != cases.keys():
            raise ValueError(f'{key}: test_class_hits와 test_cases의 시험 목록이 다릅니다')
        totals = Counter()
        for test, classes in per_test.items():
            hit_counts(classes, f'{key}.test_class_hits.{test}', minimum=0, total=cases[test])
            totals.update(classes)
        if totals != Counter(data['class_hits']):
            raise ValueError(f'{key}: test_class_hits의 분류별 합과 class_hits가 다릅니다')
    if not CASE_TIMES.isdisjoint(data) or 'generation_ns' in data:
        if not CASE_TIMES.issubset(data) or 'cases' not in data:
            raise ValueError(f'{key}: 시간 측정에는 cases, setup_ns, judge_ns가 모두 필요합니다')
        if data['cases'] == 0 and data['judge_ns']:
            raise ValueError(f'{key}: 판정 0건이면 judge_ns도 0이어야 합니다')
    if ('rejected' in data or 'max_sequence' in data) and 'cases' not in data:
        raise ValueError(f'{key}: 거절 수와 최대 시퀀스 길이에는 판정한 cases가 필요합니다')
    for reached, limit in (('depth', 'depth_limit'), ('max_sequence', 'sequence_limit')):
        if reached in data and limit in data and data[reached] > data[limit]:
            raise ValueError(f'{key}: {reached} 값이 {limit}보다 큽니다')
    return data


def add_generated_workload(total, stats, source):
    """Combine disjoint batches of the same generated check, never their configured budgets."""
    validate_workload(stats, source)
    fields(stats, {'cases'}, WORK_TIMES | {'class_hits', 'test_cases', 'test_class_hits', 'rejected',
                                           'max_sequence', 'sequence_limit', 'concurrency', 'children'}, source)
    # Children are named one by one, so a batch without any leaves no sum incomplete.
    if total and (stats.keys() - {'children'} != total.keys() - {'children'}
                  or any(stats.get(k) != total.get(k) for k in ('sequence_limit', 'concurrency'))):
        raise ValueError(f'{source}: 작업자별 통계 항목 또는 적용 한도가 다릅니다')
    for key, value in stats.items():
        if key == 'children':
            merged = {(child['kind'], child['id']): child for child in total.setdefault(key, [])}
            for child in value:
                previous = merged.get((child['kind'], child['id']))
                if previous is None:
                    total[key].append(dict(child))
                    continue
                if ('count' in previous) != ('count' in child):
                    raise ValueError(f'{source}: 일부 작업자에만 하위 측정 count가 있습니다: {child["id"]}')
                previous['duration_ns'] += child['duration_ns']
                if 'count' in child:
                    previous['count'] += child['count']
        elif key in ('class_hits', 'test_cases'):
            if key not in total:
                total[key] = Counter()
            total[key].update(value)
        elif key == 'test_class_hits':
            merged = total.setdefault(key, {})
            for test, classes in value.items():
                merged.setdefault(test, Counter()).update(classes)
        elif key in ('cases', 'rejected') or key in WORK_TIMES:
            total[key] = total.get(key, 0) + value
        elif key == 'max_sequence':
            total[key] = max(total.get(key, 0), value)
        else:
            total[key] = value


def validate_selection(batch, *, required_groups=None):
    """An external partial report may omit selection. Never infer 'all' from the checks that ran."""
    implementation = batch.get('properties')
    if 'selection' not in batch:
        if required_groups is not None and implementation:
            raise ValueError('완료 검사에는 구현 원본마다 전체 기본 구현 실행 범위(selection)가 필요합니다')
        return
    selection = batch['selection']
    fields(selection, {'mode', 'groups'}, set(), 'selection')
    mode = selection['mode']
    groups = unique_ids(selection['groups'], 'selection.groups')
    if mode not in ('all', 'subsystem', 'changed', 'no_changes'):
        raise ValueError('selection.mode: 알 수 없는 실행 범위입니다')
    if required_groups is not None and mode != 'all':
        raise ValueError('완료 검사에는 전체 기본 구현 검사 결과가 필요합니다 (selection.mode=all)')
    for group in groups:
        if group != 'properties' and not (group.startswith('properties/') and
                                          SUBSYSTEM.fullmatch(group.removeprefix('properties/'))):
            raise ValueError(f'selection.groups: 기본 구현 검사 묶음이 아닙니다: {group}')
    if mode == 'no_changes':
        if groups or batch['results'] or implementation:
            raise ValueError('selection: 변경 없음 기록에 선택 묶음 또는 실행 결과가 있습니다')
    elif not groups or not implementation:
        raise ValueError('selection: 선택한 구현 검사 묶음과 실행 결과가 필요합니다')
    if mode == 'subsystem' and (len(groups) != 1 or groups[0] == 'properties'):
        raise ValueError('selection: 서브시스템 묶음 하나가 필요합니다')
    if required_groups is not None and groups != required_groups:
        raise ValueError(f'전체 기본 구현 명세와 selection.groups 불일치: 기대 {required_groups}, 제출 {groups}')


def validate_scenario_run(summary, attempt):
    """Local completion and archived completion use the same ordinary-test identity policy."""
    run_id = summary.get('scenario_run')
    if run_id is not None:
        if text(run_id, 'scenario_run') != attempt:
            raise ValueError('일반 시험의 run_id가 이번 FORMAL_SCENARIO_RUN과 일치해야 합니다')
        return
    protection = summary.get('protection')
    if not isinstance(protection, dict):
        raise ValueError('일반 시험의 보호 범위가 필요합니다')
    protected = set(unique_ids(protection.get('scenarios'), 'protection.scenarios'))
    if protected:
        for name, test in summary['test_results'].items():
            tags = unique_ids(test.get('scenarios'), f'{name}.scenarios')
            if test['status'] != 'not_run' and not protected.isdisjoint(tags):
                raise ValueError(f'{name}: 보호 시나리오의 run_id가 필요합니다')


def validate_batch_id(items, expected):
    """The producer of a batch, not one of its workers, determines its identity."""
    batch = text(expected, '기대 실행.properties_batch')
    if not items:
        raise ValueError('properties_batch에 해당하는 구현 검사 결과가 없습니다')
    for check, item in items.items():
        if item['run'].get('batch_id') != batch:
            raise ValueError(f'{check}: run.batch_id가 기대한 전체 구현 실행(properties_batch)과 다릅니다')


def runner_batch(batch, scope, path, *, required_groups=None):
    """Validate one default runner receipt. Reused design checks keep their own original IDs."""
    fields(batch, {'revision', 'inventory_hash', 'results', 'properties', 'metrics'}, {'selection', 'ci'}, path)
    implementation = scope == 'properties'
    axis, other = ('properties', 'results') if implementation else ('results', 'properties')
    items, metrics = batch[axis], batch['metrics']
    if (not isinstance(items, dict) or batch[other] != {} or not isinstance(metrics, dict)
            or ('selection' in batch) != implementation):
        raise ValueError(f'{path}: {scope} 단일 배치의 결과와 selection이 필요합니다')
    validate_selection(batch, required_groups=required_groups)
    if implementation:
        groups = batch['selection']['groups']
        if 'reasons' in metrics and (not isinstance(metrics['reasons'], dict) or set(groups) != metrics['reasons'].keys()):
            raise ValueError(f'{path}: selection.groups와 선택 이유가 다릅니다')
        target = groups[0] if batch['selection']['mode'] == 'subsystem' else None
        if metrics.get('target') != target:
            raise ValueError(f'{path}: selection과 metrics.target이 다릅니다')
    # Historical receipts need not belong to today's catalog. Coverage also checks the adopted policy.
    contract = {'policy': {}}
    executed = reused = 0
    run_id = None
    for check, item in items.items():
        validate_evidence(item, check, batch['revision'], axis, contract)
        run = item['run']
        if run['origin'] == 'previous':
            raise ValueError(f'{path}: {check}는 이번 배치의 실행 근거가 아닙니다')
        if run['origin'] == 'reused':
            reused += 1
        else:
            if run_id is not None and run_id != run['id']:
                raise ValueError(f'{path}: 다른 실행의 검사 결과가 섞였습니다')
            run_id = run['id']
            executed += 1
    if (any(type(metrics.get(key)) is not int or metrics[key] < 0 for key in ('executed', 'reused', 'excluded'))
            or metrics['executed'] != executed or metrics['reused'] != reused
            or (metrics['excluded'] and batch.get('selection', {}).get('mode') not in ('changed', 'no_changes'))):
        raise ValueError(f'{path}: 검사별 기록과 배치 집계 불일치')
    # Old local measurements predate batch_id; their executed run IDs still have to agree.
    if implementation and any('batch_id' in item['run'] for item in items.values()):
        validate_batch_id(items, run_id)
    return items


def validate_evidence(result, key, revision, axis, contract):
    fields(result, {'status', 'collected', 'executed', 'skipped', 'evidence', 'run'}, RESULT_OPTIONS, key)
    validate_counts(result, key)
    text(result['evidence'], f'{key}.evidence')
    run = result['run']
    fields(run, {'id', 'at', 'revision', 'scope', 'origin', 'observed', 'input_hash', 'log_hash'},
           {'duration_ms', 'spawn_ms', 'workload', 'source_revision', 'batch_id', 'sources_hash', 'review_hash'},
           f'{key}.run')
    for field in ('sources_hash', 'review_hash'):
        if field in run and not re.fullmatch('[0-9a-f]{64}', text(run[field], f'{key}.run.{field}')):
            raise ValueError(f'{key}.run.{field}: 입력 파일의 SHA-256 지문이 필요합니다')
    if 'batch_id' in run:
        if axis != 'properties':
            raise ValueError(f'{key}: batch_id는 구현 검사에만 지정합니다')
        text(run['batch_id'], f'{key}.run.batch_id')
    if 'source_revision' in run:
        source = text(run['source_revision'], f'{key}.run.source_revision')
        if run['origin'] != 'reused' or source == revision:
            raise ValueError(f'{key}.run.source_revision: 다른 버전의 설계 통과를 재사용할 때만 원본 버전을 지정합니다')
    if 'duration_ms' in run:
        duration = run['duration_ms']
        if type(duration) not in (float, int) or duration < 0 or (type(duration) is float and not math.isfinite(duration)):
            raise ValueError(f'{key}: 실행 시간이 올바르지 않습니다')
    if 'spawn_ms' in run:
        spawn = run['spawn_ms']
        if type(spawn) not in (float, int) or not 0 <= spawn <= run.get('duration_ms', -1):
            raise ValueError(f'{key}: 프로세스 생성 시간(spawn_ms)이 실행 시간 범위를 벗어납니다')
    if 'workload' in run:
        validate_workload(run['workload'], key)
    if result['status'] == 'passed':
        if 'review_inputs' in contract['policy'] and 'review_hash' not in run:
            raise ValueError(f'{key}.run.review_hash: 필수 검토 파일 지문이 필요합니다')
        timeout = contract['policy'].get('timeout_seconds')
        if timeout and ('duration_ms' not in run or run['duration_ms'] > timeout * 1000):
            raise ValueError(f'{key}: 제한 시간 {timeout}초 이내의 실행 근거가 필요합니다')
        if problem := pass_problem(result, run.get('workload', {}), contract):
            raise ValueError(f'{key}: {problem}인 결과는 통과가 아닙니다')
    if run['scope'] != ('formal' if axis == 'results' else 'properties'):
        raise ValueError(f'{key}: 설계·기본 구현 결과를 다른 실행 범위로 대체할 수 없습니다')
    if run['origin'] == 'reused' and (axis != 'results' or result['status'] != 'passed'):
        raise ValueError(f'{key}: 통과한 설계 검사만 재사용할 수 있습니다')
    if run['revision'] != revision or run['origin'] not in ('executed', 'reused', 'previous'):
        raise ValueError(f'{key}: 실행 버전 또는 출처가 올바르지 않습니다')
    if type(run['observed']) is not bool or (not run['observed'] and run['origin'] != 'executed'):
        raise ValueError(f'{key}: 입력 관찰이 불완전한 결과는 재사용할 수 없습니다')
    for field in ('id', 'input_hash', 'log_hash', 'at'):
        text(run[field], f'{key}.run.{field}')
    if datetime.fromisoformat(run['at']).tzinfo is None:
        raise ValueError(f'{key}: 실행 시각에 시간대가 필요합니다')
