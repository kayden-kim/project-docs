# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1", "markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""List what to review when a verification rule, scenario, check or file changes.

Reads catalogs, mappings and optionally Git changes. Never runs or judges a check.
"""

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import sys

if __name__ == '__main__':
    sys.dont_write_bytecode = True

import formal
import formal_sync
from formal_contract import FORMAL, PROJECT_SKILLS, catalog, design_folders, read, unique_ids
from formal_coverage import DEFAULT_OUTPUT, adopted_scenarios, report

AXES = {'formal': 'design', 'properties': 'implementation'}
SPECS = 'docs/specs'
NOTE = '검토 대상 목록입니다. 검사를 실행하지 않으며 통과·의미 일치를 판정하지 않습니다.'
GAPS = {
    'no_design_check': '설계 검사 연결 없음',
    'no_implementation_check': '구현 검사 연결 없음',
    'no_manifest': '검사를 실행할 명세 없음',
    'unlinked_check': '명세에는 있으나 규칙 연결 없음',
    'unlinked_scenario': '연결한 규칙 없음',
    'unadopted_scenario': '현재 채택되지 않은 시나리오',
    'unowned_path': '명세·코드 대조 기록·스펙 어디에도 없는 경로',
    'missing_input': '명세에 등록한 입력이 없음',
    'missing_cover_path': '코드 대조 기록의 파일이 없음',
    'no_coverage_record': '코드 대조 기록(coverage.json의 covers) 없음',
    'unresolved_cover_check': '코드 대조 기록의 검사 이름을 확인할 수 없어 함께 표시',
}


class Rules:
    """One reviewed catalog with its effective scenario inheritance and check links."""

    def __init__(self, data, adopted=None):
        groups, checks, _ = catalog(data)
        if adopted is None:
            # A previous catalog may name scenarios that were removed since. Validate it against its own.
            exclusions = data.get('scenario_exclusions')
            adopted = dict.fromkeys(
                [*(tag for row in groups['formal']['rules'].values() for tag in row['scenarios']),
                 *(exclusions if isinstance(exclusions, dict) else ()),
                 *unique_ids(data.get('protection', {}).get('scenarios', []), 'protection.scenarios')], {})
        report(data, adopted=adopted)  # Same scenario, exclusion, protection and mutation rules as coverage.
        self.data, self.required = data, checks
        self.rows = {key: {axis: groups[scope][group][key] for scope, axis in AXES.items()}
                     for group in ('rules', 'boundaries') for key in groups['formal'][group]}
        self.links, self.axis = {}, {}
        for key, row in self.rows.items():
            for axis in AXES.values():
                for check in row[axis].get('checks', ()):
                    self.links.setdefault(check, set()).add(key)
                    self.axis[check] = axis
        self.tags = set(adopted)

    def scenarios(self, key):
        row = self.rows.get(key)
        if row is None:
            return set()
        own = row['design'].get('scenarios')
        return set(self.rows[key.partition('/')[0]]['design']['scenarios'] if own is None else own)

    def checks(self, key, axis):
        return set(self.rows.get(key, {}).get(axis, {}).get('checks', ()))

    def meaning(self, key):
        """What boundaries inherit from their rule: links and coverage levels are their own."""
        row = self.rows[key]['design']
        return ({name: value for name, value in row.items() if name not in ('checks', 'coverage', 'note', 'bindings')},
                self.scenarios(key))

    def section(self, name):
        return self.data.get(name, {})

    def protected(self, name):
        return set(self.data.get('protection', {}).get(name, []))


def mapping_changes(kind, before, after):
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        if name in before and name in after and old == new:
            continue
        item = {'kind': kind, 'id': name,
                'change': 'added' if name not in before else 'removed' if name not in after else 'changed'}
        if isinstance(old, dict) and isinstance(new, dict):
            item['fields'] = sorted(field for field in old.keys() | new.keys() if old.get(field) != new.get(field))
        yield item


def changes(old, new):
    found = {}
    for key in sorted(old.rows.keys() | new.rows.keys()):
        if key not in old.rows or key not in new.rows:
            found[key] = {'kind': 'rule', 'id': key, 'change': 'added' if key in new.rows else 'removed'}
            continue
        fields = []
        for axis in AXES.values():
            before, after = old.rows[key][axis], new.rows[key][axis]
            prefix = '' if axis == 'design' else 'implementation.'
            fields.extend(prefix + name for name in sorted(before.keys() | after.keys())
                          if name != 'scenarios' and before.get(name) != after.get(name))
        if old.scenarios(key) != new.scenarios(key):
            fields.append('scenarios')
        if fields:
            found[key] = {'kind': 'rule', 'id': key, 'change': 'changed', 'fields': fields}
    for parent in [key for key in found if '/' not in key]:
        if parent in old.rows and parent in new.rows and old.meaning(parent) != new.meaning(parent):
            for key in sorted(old.rows.keys() & new.rows.keys()):
                if key.startswith(f'{parent}/') and key not in found:
                    found[key] = {'kind': 'rule', 'id': key, 'change': 'inherited'}
    result = [found[key] for key in sorted(found)]
    for kind, name in (('check_policy', 'check_policy'), ('minimums', 'minimums'), ('mutation', 'mutations'),
                       ('exclusion', 'scenario_exclusions'), ('review', 'rule_reviews'),
                       ('scenario_review', 'scenario_reviews')):
        result.extend(mapping_changes(kind, old.section(name), new.section(name)))
    for section in ('rules', 'scenarios', 'mutations'):
        before, after = old.protected(section), new.protected(section)
        result.extend({'kind': 'protection', 'section': section, 'id': name,
                       'change': 'added' if name in after else 'removed'} for name in sorted(before ^ after))
    return result


def manifests(files, required):
    """Every execution manifest the default runner finds, with the inputs that select it."""
    validator = formal.manifest_validator()
    found = {}
    owners, commands, extended_owners, extended_commands = {}, {}, {}, {}

    def add(folder, filename, tier, scope, group, data, inputs):
        found[(folder / filename).as_posix()] = {'folder': folder, 'tier': tier, 'scope': scope, 'group': group,
                                                'checks': set(data['commands']), 'inputs': inputs}

    for group, folder in design_folders().items():
        data = formal.manifest(folder, validator)
        formal.register_commands(data, group, False, owners, commands)
        add(folder, 'manifest.json', 'main', 'formal', group, data,
            set(data['inputs']) | formal.implicit_inputs(folder, files))
    for folder in formal.property_folders():
        data = formal.manifest(folder, validator)
        group = formal.property_group(folder)
        formal.register_commands(data, group, True, owners, commands)
        inputs = set(data['inputs']) | formal.implicit_inputs(folder, files)
        add(folder, 'manifest.json', 'main', 'properties', group, data, inputs)
        if (folder / 'extended.json').exists():
            extra = formal.manifest(folder, validator, 'extended.json')
            formal.require_extension_ids(extra['commands'], data['commands'], required)
            group = formal.property_group(folder, extended=True)
            formal.register_commands(extra, group, True, extended_owners, extended_commands)
            add(folder, 'extended.json', 'extended', 'properties-extended', group, extra,
                inputs | set(extra['inputs']) | {(folder / 'extended.json').as_posix()})
    return found


def repo_path(value, where):
    path = PurePosixPath(value)
    if not value.strip() or path.is_absolute() or not path.parts or '..' in path.parts or ':' in path.parts[0]:
        raise ValueError(f'{where}: 저장소 루트 기준의 상대 경로가 필요합니다: {value!r}')
    return path.as_posix()


def coverage_records(folders):
    """Return {group ID: covers or None} with the path rules that formal-sync applies."""
    records = {}
    for group, folder in folders.items():
        source = folder / 'coverage.json'
        data = read(source) if source.is_file() else {}
        if not isinstance(data, dict):
            raise ValueError(f'{source.as_posix()}: 객체가 필요합니다')
        covers = data.get('covers')
        if covers is not None and not isinstance(covers, list):
            raise ValueError(f'{source.as_posix()}: covers는 배열이어야 합니다')
        entries = None if covers is None else []
        for index, entry in enumerate(covers or ()):
            where = f'{source.as_posix()} covers[{index}]'
            try:
                entries.append(formal_sync.cover(entry))
            except ValueError as error:
                raise ValueError(f'{where}: {error}') from error
        records[group] = entries
    return records


def related(entry, path):
    """The same file, or one is a directory containing the other. Deleted files still match."""
    entry = entry.rstrip('/')
    return entry == path or entry.startswith(path + '/') or path.startswith(entry + '/')


def spec_of(tag):
    return f'{SPECS}/{tag.rpartition(":")[0]}'


def maintenance(owned, selected, specs, code_maps, locations, baseline, linked):
    """Split what a person reviews from what the default runner recreates. Paths follow the runner."""
    inputs = {entry for row in selected.values() for entry in row['inputs']}
    inputs.update(row['path'] for row in locations)
    inputs.difference_update(owned, specs, code_maps, (formal.INVENTORY.as_posix(), baseline))
    inputs = sorted(name for name in inputs if not name.startswith(('.work/reports/', './.work/reports/')))
    receipts = {}
    for name in selected:
        row = owned[name]
        receipts.setdefault(row['scope'], set()).add((formal.OUTPUT / row['group'] / 'last.json').as_posix())
    generated = [{'scope': scope, 'refresh': f'just {scope}',
                  'paths': [(formal.OUTPUT / f'{scope}.json').as_posix(), *sorted(paths)]}
                 for scope, paths in sorted(receipts.items())]
    if linked:
        generated.append({'scope': 'coverage', 'refresh': 'just formal-coverage --current',
                          'paths': [DEFAULT_OUTPUT.as_posix()]})
    return {
        'review': {'catalog': [formal.INVENTORY.as_posix()] if linked else [], 'specs': specs,
                   'code_maps': code_maps, 'inputs': inputs},
        'manifests': {name: f'just formal-manifest {name} --check' if re.fullmatch(r'[A-Za-z0-9_./-]+', name)
                      else None for name in selected},
        'generated': generated,
    }


def query(root, *, rules=(), scenarios=(), checks=(), paths=(), baseline=None, since=None):
    if not (rules or scenarios or checks or paths or baseline or since):
        raise ValueError('--rule, --scenario, --check, --path, --baseline, --since 중 하나 이상을 지정하세요')
    adopted = adopted_scenarios(root)
    current = Rules(read(formal.INVENTORY), adopted)
    previous = Rules(read(Path(baseline))) if baseline else None
    versions = [current, previous] if previous else [current]
    files = formal.Workspace()
    owned = manifests(files, current.required)
    designs = {m['group']: m for m in owned.values() if m['scope'] == 'formal'}
    records = coverage_records({group: m['folder'] for group, m in designs.items()})

    all_keys = set().union(*(v.rows for v in versions))
    all_tags = set().union(*(v.tags for v in versions))
    predicates = {}
    for version in versions:
        for check, policy in version.data['check_policy'].items():
            predicates.setdefault(check, set()).update(policy.get('required_predicates', ()))
    labels_of = lambda names: set(names).union(*(predicates.get(name, ()) for name in names))

    # full: rows whose every link is reviewed. seeds: individual checks reached without a rule selector.
    full, seeds, tags, mutation_ids, gaps = set(), set(), set(), set(), set()

    def subtree(key):
        return {key} | {other for other in all_keys if other.startswith(f'{key}/')}

    def linked(tag):
        return {key for v in versions for key in v.rows if tag in v.scenarios(key)}

    def select_tag(tag):
        tags.add(tag)
        full.update(linked(tag))

    for key in rules:
        if key not in all_keys:
            raise ValueError(f'--rule: 규칙 목록에 없는 ID: {key}')
        full.update(subtree(key))
    for tag in scenarios:
        if tag not in all_tags:
            raise ValueError(f'--scenario: 채택 스펙과 이전 목록에 없는 시나리오: {tag}')
        select_tag(tag)
    for check in checks:
        if not any(check in v.links for v in versions) and not any(check in m['checks'] for m in owned.values()):
            raise ValueError(f'--check: 규칙 목록과 실행 명세에 없는 검사 ID: {check}')
        seeds.add(check)
    selected_paths = [repo_path(value.replace('\\', '/'), '--path') for value in paths]
    changed, review_inputs = set(), {}
    callers, omitted = [], []
    if since is not None:
        since = formal_sync.commit_id(root, since, '--since')
        repository = formal_sync.Repository(root)
        delta, renames = repository.changes(since)
        changed.update(delta)
        changed.update(renames)
        covered = {entry['path'] for entries in records.values() for entry in entries or ()}
        covered.update([renames[path] for path in covered if path in renames])
        inputs = {entry for manifest in owned.values() for entry in manifest['inputs']}
        # Only changed product code that a record or manifest declares starts a caller search.
        verification = tuple(f'{home.as_posix()}/' for home in (FORMAL, PROJECT_SKILLS))
        sources = [item for path, item in sorted(delta.items())
                   if not path.startswith(verification)
                   and (path in covered or item.get('old_path') in covered
                        or any(related(entry, path) for entry in inputs))]
        callers, omitted = formal_sync.find_callers(repository, repository.tree(since), sources, changed, covered)
    for path in sorted(changed.union(selected_paths)):
        matched = False
        removed = path in changed and not (root / path).exists()
        for manifest in owned.values():
            # A removed model file is absent from implicit_inputs in the current checkout. The group ID
            # survives a move between the two asset locations, so its removed files still belong to it.
            homes = ()
            if manifest['scope'] == 'formal':
                group = manifest['group']
                homes = ((FORMAL / group.removeprefix('verify-'), PROJECT_SKILLS / group) if removed
                         else (manifest['folder'],))
            home = next((f'{h.as_posix()}/' for h in homes if path.startswith(f'{h.as_posix()}/')), None)
            implicit = home is not None and path.removeprefix(home) not in ('SKILL.md', 'coverage.json')
            if (implicit or related(formal.MANIFEST_SCHEMA.as_posix(), path)
                    or any(related(entry, path) for entry in manifest['inputs'])):
                matched = True
                seeds.update(manifest['checks'])
                if path in changed:
                    for check in manifest['checks']:
                        review_inputs.setdefault(check, set()).add(path)
            elif home is not None:
                matched = True
                seeds.update(manifest['checks'])
        for group, entries in records.items():
            for entry in entries or ():
                if entry['path'] == path or entry['path'].startswith(path + '/'):
                    matched = True
                    ids, labels = designs[group]['checks'], set(entry['checks'])
                    hits = {check for check in ids if labels & labels_of([check])}
                    # An unknown label cannot narrow the model group: keep every check of it.
                    seeds.update(hits if hits and not labels - labels_of(ids) else ids)
        for tag in all_tags:
            spec = spec_of(tag)
            if spec == path or spec.startswith(path + '/'):
                matched = True
                select_tag(tag)
        if not matched:
            if path not in changed and not (root / path).exists():
                raise ValueError(f'--path: 파일이 없고 어떤 명세·기록에도 없는 경로: {path}')
            gaps.add(('unowned_path', path))

    found = []
    if previous:
        found = changes(previous, current)
        for item in found:
            kind, name = item['kind'], item['id']
            if kind == 'rule':
                full.add(name)
            elif kind in ('check_policy', 'minimums'):
                seeds.add(name)
            elif kind == 'mutation':
                mutation_ids.add(name)
            elif kind in ('exclusion', 'scenario_review'):
                select_tag(name)
            elif kind == 'review' or item['section'] == 'rules':
                full.update(subtree(name))
            elif item['section'] == 'scenarios':
                select_tag(name)
            else:
                mutation_ids.add(name)

    # A rule selector does not pull in other rules that share its checks; each check lists them itself.
    keys = full | {key for v in versions for check in seeds for key in v.links.get(check, ())}
    for version in versions:
        for key in full:
            for axis in AXES.values():
                seeds.update(version.checks(key, axis))
    mutations, paired = {}, set()
    protected = current.protected('mutations')
    formerly_protected = previous.protected('mutations') if previous else set()
    for name in sorted(set().union(*(v.section('mutations') for v in versions))):
        specs = [v.section('mutations')[name] for v in versions if name in v.section('mutations')]
        if name not in mutation_ids and not any(
                spec['target'] in full or {spec['check'], spec.get('unit_check')} & seeds for spec in specs):
            continue
        now = current.section('mutations').get(name)
        then = previous.section('mutations').get(name) if previous else None
        spec = now or then
        state = ('current' if not previous or now == then else
                 'added' if not then else 'removed' if not now else 'changed')
        item = {'state': state, 'axis': 'design' if spec['axis'] == 'design' else 'implementation',
                'target': spec['target'], 'check': spec['check'], 'unit_check': spec.get('unit_check'),
                'protected': name in protected,
                'min_rounds': spec.get('min_rounds', 1) if name in protected else None}
        if then and (state == 'changed' or (name in formerly_protected) != item['protected']):
            item['former'] = {key: then.get(key) for key in ('target', 'check', 'unit_check')}
            item['former']['min_rounds'] = then.get('min_rounds', 1) if name in formerly_protected else None
        mutations[name] = item
        for spec in specs:
            paired.update(filter(None, (spec['check'], spec.get('unit_check'))))
            if name in mutation_ids:
                keys.add(spec['target'])
    affected = seeds | paired

    rule_rows = {}
    for key in sorted(keys):
        version = current if key in current.rows else previous
        row = version.rows[key]
        now = {axis: current.checks(key, axis) for axis in AXES.values()}
        item = {'state': 'removed' if version is previous else
                         'added' if previous and key not in previous.rows else 'current',
                'source': version.rows[key.partition('/')[0]]['design']['source'],
                'coverage': {axis: row[axis]['coverage'] for axis in AXES.values()},
                'checks': {axis: sorted(values) for axis, values in now.items()},
                'former_checks': {axis: sorted(previous.checks(key, axis) - now[axis]) if previous else []
                                  for axis in AXES.values()},
                'scenarios': sorted(current.scenarios(key)),
                'former_scenarios': sorted(previous.scenarios(key) - current.scenarios(key)) if previous else []}
        for field in ('bindings', 'binding_classes'):
            details = {check: evidence for axis in row.values() for check, evidence in axis.get(field, {}).items()}
            if details:
                item[field] = details
        rule_rows[key] = item
        tags.update(item['scenarios'], item['former_scenarios'])
        if key in current.rows:
            for axis in AXES.values():
                if not now[axis] and row[axis]['coverage'] != 'not_applicable':
                    gaps.add((f'no_{axis}_check', key))

    exclusions = current.section('scenario_exclusions')
    scenario_rows = {}
    for tag in sorted(tags):
        state = 'excluded' if tag in exclusions else 'adopted' if tag in adopted else 'former'
        links = sorted(key for key in current.rows if tag in current.scenarios(key))
        former = sorted(key for key in previous.rows if tag in previous.scenarios(key)
                        and key not in links) if previous else []
        scenario_rows[tag] = {'spec': spec_of(tag), 'state': state, 'rules': links, 'former_rules': former}
        if state == 'former':
            gaps.add(('unadopted_scenario', tag))
        elif state == 'adopted' and not links:
            gaps.add(('unlinked_scenario', tag))

    check_rows = {}
    for check in sorted(affected):
        version = next((v for v in versions if check in v.links), None)
        runs = sorted(name for name, m in owned.items() if check in m['checks'])
        now = current.links.get(check, set())
        policy = version.data['check_policy'][check] if version else {}
        tests = set(current.data['check_policy'].get(check, {}).get('test_ids', ()))
        old_tests = set(previous.data['check_policy'].get(check, {}).get('test_ids', ())) if previous else set()
        axis = version.axis[check] if version else (
            'design' if owned[runs[0]]['scope'] == 'formal' else 'implementation')
        check_rows[check] = {
            'state': 'current' if version is current else 'removed' if version else 'unlinked',
            'axis': axis, 'kind': policy.get('kind'), 'rules': sorted(now),
            'former_rules': sorted(previous.links.get(check, set()) - now) if previous else [],
            'test_ids': sorted(tests), 'former_test_ids': sorted(old_tests - tests), 'manifests': runs}
        if not now and runs:
            gaps.add(('unlinked_check', check))
        elif now and not any(owned[name]['tier'] == 'main' for name in runs):
            gaps.add(('no_manifest', check))

    manifest_rows = {}
    for name, manifest in sorted(owned.items()):
        selected = manifest['checks'] & affected
        if not selected:
            continue
        inputs = sorted(manifest['inputs'])
        manifest_rows[name] = {'tier': manifest['tier'], 'checks': sorted(selected), 'inputs': inputs}
        gaps.update(('missing_input', f'{name}: {entry}') for entry in inputs
                    if entry not in files.names and not files.under(entry))

    review_candidates = {}
    protected_rules = current.protected('rules')
    for check, inputs in sorted(review_inputs.items()):
        rules_to_review = {key.partition('/')[0] for key in current.links.get(check, ())} & protected_rules
        if rules_to_review:
            review_candidates[check] = {'axis': current.axis[check], 'rules': sorted(rules_to_review),
                                        'paths': sorted(inputs)}

    # An implementation-only change can still affect the observation mapped by its rule's model.
    related_design = {check for key in keys for check in current.checks(key, 'design')}
    locations, code_maps = [], []
    for group, entries in records.items():
        group_checks = designs[group]['checks']
        selected = group_checks & affected
        related_checks = group_checks & related_design
        if not selected and not related_checks:
            continue
        code_map = (designs[group]['folder'] / 'coverage.json').as_posix()
        known, wanted = labels_of(group_checks), labels_of(selected)
        related_labels = labels_of(related_checks)
        count = len(locations)
        for entry in entries or ():
            if not selected and not entry.get('role'):
                continue
            labels = set(entry['checks'])
            match = ('skill' if not labels else 'unresolved' if labels - known else
                     'check' if labels & wanted else
                     'rule' if entry.get('role') and labels & related_labels else None)
            if match is None:
                continue
            exists = entry['path'] in files.names
            locations.append({'skill': group, **entry, 'match': match, 'exists': exists})
            if not exists:
                gaps.add(('missing_cover_path', f'{group}: {entry["path"]}'))
            if match == 'unresolved':
                gaps.add(('unresolved_cover_check', f'{group}: {entry["path"]}'))
        if selected and len(locations) == count:
            gaps.add(('no_coverage_record', group))
        if (selected or len(locations) > count) and code_map in files.names:
            code_maps.append(code_map)

    def protection(section, relevant):
        now = current.protected(section)
        then = previous.protected(section) if previous else now
        return {name: 'current' if name in now and name in then else 'added' if name in now else 'removed'
                for name in sorted((now | then) & relevant)}

    specs = sorted({row['spec'] for row in scenario_rows.values()})
    baseline_path = Path(baseline).as_posix() if baseline else None
    previous_input = Path(baseline).resolve() if baseline else None
    if previous_input and previous_input.is_relative_to(root):
        previous_input = previous_input.relative_to(root).as_posix()

    return {
        'version': 1, 'note': NOTE, 'revision': current.data['revision'],
        'baseline_revision': previous.data['revision'] if previous else None,
        'selection': {'rule': list(rules), 'scenario': list(scenarios), 'check': list(checks),
                      'path': selected_paths, 'baseline': baseline_path, 'since': since},
        'review_candidates': review_candidates,
        'caller_candidates': callers, 'omitted_references': omitted,
        'changes': found, 'rules': rule_rows, 'scenarios': scenario_rows,
        'specs': specs,
        'checks': check_rows, 'manifests': manifest_rows, 'implementation_locations': locations,
        'maintenance': maintenance(owned, manifest_rows, specs, code_maps, locations, previous_input,
                                   bool(found or rule_rows or scenario_rows or check_rows)),
        'protection': {'rules': protection('rules', {key.partition('/')[0] for key in keys}),
                       'scenarios': protection('scenarios', tags),
                       'mutations': protection('mutations', set(mutations))},
        'mutations': mutations,
        'gaps': [{'gap': code, 'id': subject} for code, subject in sorted(gaps)],
    }


def render(result):
    old = result['baseline_revision']
    lines = [result['note'], f'목록 {result["revision"]}' + (f' (이전 {old})' if old else '')]

    def section(title, rows):
        if rows:
            lines.append(f'{title}:')
            lines.extend(f'  {row}' for row in rows)

    def former(values):
        return f' (이전: {", ".join(values)})' if values else ''

    if old:
        section('변경', [f'{item["change"]} {item["kind"]} '
                       f'{item["section"] + ":" if "section" in item else ""}{item["id"]}'
                       f'{" (" + ", ".join(item["fields"]) + ")" if item.get("fields") else ""}'
                       for item in result['changes']] or ['규칙 목록 변경 없음'])
    section('규칙·경계조건', [f'{key}' + ('' if row['state'] == 'current' else f' [{row["state"]}]')
                        + f' 설계 {row["coverage"]["design"]}, 구현 {row["coverage"]["implementation"]}'
                        for key, row in result['rules'].items()])
    section('보호 규칙별 시험·명제', [
        f'{key} → {check}: {", ".join(names)}'
        + (f' · 시험별 필수 분류 {floors}' if (floors := row.get('binding_classes', {}).get(check)) else '')
        for key, row in result['rules'].items() for check, names in row.get('bindings', {}).items()])
    section('시나리오', [f'{tag} → {row["spec"]}' + ('' if row['state'] == 'adopted' else f' [{row["state"]}]')
                     for tag, row in result['scenarios'].items()])
    section('검사', [f'{"설계" if row["axis"] == "design" else "구현"} {check} [{row["kind"] or row["state"]}]'
                   f' → {", ".join(row["manifests"]) or "명세 없음"}{former(row["former_rules"])}'
                   + (f'\n    시험: {", ".join(row["test_ids"])}' if row['test_ids'] else '')
                   + (f'\n    이전 시험: {", ".join(row["former_test_ids"])}' if row['former_test_ids'] else '')
                   for check, row in result['checks'].items()])
    section('명세 입력', [f'{name}: {", ".join(row["inputs"])}' for name, row in result['manifests'].items()])
    section('보호 규칙 재검토 후보 (검사 입력 변경)', [
        f'{", ".join(row["rules"])} · {check} ({"모델·명제" if row["axis"] == "design" else "생성기·기대값"}): '
        + ', '.join(row['paths']) for check, row in result['review_candidates'].items()])
    section('구현 위치', [(formal_sync.ROLES[row['role']] + ' ' if 'role' in row else '') + row['path']
                      + (f' ({", ".join(row["symbols"])})' if row['symbols'] else '')
                      + f' [{row["skill"]}, {row["match"]}]' for row in result['implementation_locations']])
    section('호출 후보 (이름 대조로 자동 발견, 선언한 대응·확인한 호출 아님, 검사 선택에는 반영하지 않음)',
            formal_sync.caller_lines(result['caller_candidates'], result['omitted_references']))
    section('보호', [f'{kind} {name} [{state}]' for kind, names in result['protection'].items()
                   for name, state in names.items()])
    def rounds(row):
        after = row['min_rounds']
        before = row.get('former', {}).get('min_rounds', after)
        if before != after:
            return f' · 최소 회차 {before or "없음"} → {after or "없음"}'
        return f' · 최소 {after}회' if after else ''

    section('변형', [f'{name} [{row["state"]}] {row["target"]}: {row["check"]}'
                   + (f' ↔ {row["unit_check"]}' if row['unit_check'] else '') + rounds(row)
                   for name, row in result['mutations'].items()])
    section('빠진 대응', [f'{GAPS[item["gap"]]}: {item["id"]}' for item in result['gaps']])
    plan = result['maintenance']
    review = plan['review']
    section('수동 검토·수정 후보 (전부 고치라는 뜻이 아님)',
            [f'{title}: {", ".join(review[name])}'
             for name, title in (('catalog', '규칙 목록'), ('specs', '연결 스펙'), ('code_maps', '코드 대조 기록'))
             if review[name]]
            + (['모델·시험·선언 입력: 위 「명세 입력」·「구현 위치」의 파일 (실행 명세는 아래)'] if review['inputs'] else []))
    section('실행 명세 (생성 도구를 써도 검토 대상이며 수동 설정을 덮어쓰지 않음)',
            [f'{name} → 대조: {command or "프로젝트 명세 대조 절차 사용"}'
             for name, command in plan['manifests'].items()])
    section('다시 생성할 결과 (직접 수정하지 않음, 기본 실행기 경로)',
            [f'{row["refresh"]} → {", ".join(row["paths"])}' for row in plan['generated']])
    if not review['catalog']:
        lines.append('선택과 연결된 검토·재생성 대상이 없습니다. 영향이 없다는 뜻은 아닙니다.')
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description='검증 규칙 변경의 영향 범위를 읽기 전용으로 조회합니다.',
                                     epilog='선택 옵션은 반복할 수 있고 결과를 합칩니다. '
                                            '종료 코드: 0 조회 완료(통과 아님), 2 선택·목록 오류',
                                     allow_abbrev=False)
    parser.add_argument('--rule', action='append', default=[], help='규칙 ID 또는 규칙/경계조건 ID')
    parser.add_argument('--scenario', action='append', default=[], help='스펙파일:시나리오ID')
    parser.add_argument('--check', action='append', default=[], help='검사 ID')
    parser.add_argument('--path', action='append', default=[], help='저장소 루트 기준 파일·디렉터리')
    parser.add_argument('--baseline', help='비교할 이전 규칙 목록 JSON')
    parser.add_argument('--since', help='이 커밋 ID 이후 변경 파일로 영향 범위와 보호 규칙의 재검토 후보 조회')
    parser.add_argument('--json', action='store_true', help='JSON으로 출력')
    args = parser.parse_args(argv)
    try:
        result = query(Path.cwd().resolve(), rules=args.rule, scenarios=args.scenario, checks=args.check,
                       paths=args.path, baseline=args.baseline, since=args.since)
    except (OSError, ValueError) as error:
        print(f'formal-impact: {error}', file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render(result))
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
    sys.exit(main())
