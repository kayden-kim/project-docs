# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Select verification groups by their inputs, not by the model's sync commit."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import chain, groupby
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter_ns
from uuid import uuid4

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError

sys.dont_write_bytecode = True
from formal_contract import (RESULT_OPTIONS, SUBSYSTEM, catalog, design_folders, design_target, fields,
                             pass_problem, policy_problem, read, read_inventory, runner_batch, serial_checks, text, validate_counts,
                             validate_workload, workload_ms)
from formal_workspace import Workspace, ci_identity, file_hash


PROPERTIES = Path('tests/properties')
MANIFEST_SCHEMA = Path('docs/templates/formal-manifest.v1.schema.json')
OUTPUT = Path('.work/reports/formal')
INVENTORY = Path('formal-coverage.json')
# invoke_command always sets TEMP, TMP and TMPDIR to a fresh per-check directory.
# A caller's temporary location is not an input unless the manifest explicitly lists it.
BASE_ENV = ('PATH', 'SystemRoot', 'COMSPEC', 'PATHEXT', 'HOME', 'USERPROFILE', 'LANG')
# Not compared as unclassified files. Reporting is downstream of execution; an actual check of these tools
# still declares them in inputs.
IGNORED = frozenset(('README.md', INVENTORY.as_posix(), 'scripts/formal_coverage.py', 'scripts/formal_impact.py',
                     'scripts/formal_guard.py', 'scripts/formal_mutations.py', 'scripts/formal_verify.py'))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def milliseconds(ns):
    return round(ns / 1_000_000, 3)


def case_cost(workload):
    """Use measured totals only. A generator discard is not a product rejection."""
    cases, rejected = workload.get('cases'), workload.get('rejected')
    attempts = cases + rejected if rejected is not None else None
    phases = workload_ms(workload)
    return {'cases': cases, 'rejected': rejected,
            'rejection_percent': round(100 * rejected / attempts, 4) if attempts else None,
            'generation_ms': phases['generation_ms'], 'setup_ms': phases['setup_ms'], 'judge_ms': phases['judge_ms']}


def strings(values, where):
    if not isinstance(values, list):
        raise ValueError(f'{where}: 문자열 배열이 필요합니다')
    return [text(value, where) for value in values]


def manifest_validator():
    schema = read(MANIFEST_SCHEMA)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as error:
        raise ValueError(f'{MANIFEST_SCHEMA} {error.json_path}: {error.message}') from error
    return Draft202012Validator(schema)


def validate_manifest(data, path, validator):
    try:
        validator.validate(data)
    except ValidationError as error:
        # Do not echo arguments or accidentally supplied environment values.
        detail = error.message if error.validator in ('required', 'additionalProperties') else error.validator
        raise ValueError(f'{path} {error.json_path}: 실행 명세 v1 규격 위반 ({detail})') from error
    return data


def manifest(folder, validator, filename='manifest.json'):
    path = folder / filename
    return validate_manifest(read(path), path, validator)


class SharedInputs:
    """One immutable unclassified path map per content version, not per group."""

    def __init__(self, files, names, expected=None):
        self.files = files
        if expected is None:
            self.shared = {name: files[name] for name in sorted(names)}
            self.encoded = json.dumps(self.shared, ensure_ascii=False).encode()
            self.ref = hashlib.sha256(self.encoded).hexdigest()
        else:
            # Recheck all contents in a fresh workspace, but don't serialize the same map twice.
            if names != expected.shared.keys() or any(files[k] != v for k, v in expected.shared.items()):
                raise ValueError('검증 중 입력이 바뀌었습니다. 정상 실행 근거를 저장하지 않습니다')
            self.shared, self.encoded, self.ref = expected.shared, expected.encoded, expected.ref
        self.comparisons = {}
        self.changed = {}  # path that differs from a compared record -> added, modified or removed
        self.unclassified_reruns = set()  # passed checks whose group's only input difference is in `changed`

    def path(self, ref):
        return OUTPUT / 'inputs' / f'{ref}.json'

    def save(self):
        path = self.path(self.ref)
        if self.ref in self.comparisons and self.comparisons[self.ref] == ():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.encoded)

    def changes(self, ref):
        if ref not in self.comparisons:
            try:
                raw = self.path(ref).read_bytes()
            except FileNotFoundError:
                raw = None
            if raw is None or hashlib.sha256(raw).hexdigest() != ref:
                self.comparisons[ref] = None
            elif ref == self.ref:
                self.comparisons[ref] = ()
            else:
                # Registration by another group is not an edit. Compare content even
                # if that group's files were otherwise unnecessary in this scope.
                old = json.loads(raw)
                names = old.keys() | self.shared.keys()
                changed = tuple(sorted(name for name in names
                                       if name not in self.files.names or old.get(name) != self.files[name]))
                self.comparisons[ref] = changed
                for name in changed:
                    kind = 'removed' if name not in self.files.names else 'modified' if name in old else 'added'
                    self.changed.setdefault(name, kind)
        return self.comparisons[ref]


def parent(name):
    return name.rpartition('/')[0] or '.'


def input_stage(files, unclassified, skip, list_ns, elapsed_ns):
    """What one stage listed and fingerprinted, and its unclassified worker ns per directory.

    `work_ms` sums concurrent reads; only `list_ms` and `read_wall_ms` are wall time.
    """
    totals = {'unclassified': [0, 0, 0], 'other': [0, 0, 0]}
    folders = Counter()
    for name, size, ns in files.reads(skip):
        total = totals['other']
        if name in unclassified:
            total = totals['unclassified']
            folders[parent(name)] += ns
        total[0] += 1
        total[1] += size
        total[2] += ns
    stage = {'list_ms': milliseconds(list_ns), 'read_wall_ms': milliseconds(elapsed_ns - list_ns),
             **{source: {'files': count, 'bytes': size, 'work_ms': milliseconds(ns)}
                for source, (count, size, ns) in totals.items()}}
    return stage, folders


def unclassified_summary(shared, work, limit=10):
    """Unclassified inputs by directory: those that changed first, then the most expensive to read.

    A comparison needs an earlier record, so `changed` and `rerun` are None, not zero, without one.
    """
    compared = any(changes is not None for changes in shared.comparisons.values())
    rows = {}  # directory -> [files, bytes, changed]
    for name in shared.shared:
        row = rows.setdefault(parent(name), [0, 0, 0])
        row[0] += 1
        row[1] += shared.files.size(name)
    for name in shared.changed:
        rows.setdefault(parent(name), [0, 0, 0])[2] += 1
    ordered = sorted(rows, key=lambda path: (-rows[path][2], -work[path], -rows[path][0], path))
    listed, omitted = ordered[:limit], ordered[limit:]
    # Declared neighbours suggest a registration that missed a file rather than an unrelated directory.
    registered = dict.fromkeys(listed, 0)
    if listed:
        for name in shared.files.names:
            folder = parent(name)
            if folder in registered and name not in shared.shared and name not in IGNORED:
                registered[folder] += 1
    kinds = Counter(shared.changed.values())
    return {
        'files': len(shared.shared), 'bytes': sum(row[1] for row in rows.values()),
        'changed': {kind: kinds[kind] for kind in ('added', 'modified', 'removed')} if compared else None,
        'rerun': {'checks': len(shared.unclassified_reruns), 'check_ms': None} if compared else None,
        'paths': [{'path': path, 'files': rows[path][0], 'bytes': rows[path][1],
                   'changed': rows[path][2] if compared else None, 'registered': registered[path],
                   'collect_work_ms': milliseconds(work[path]), 'recheck_work_ms': None} for path in listed],
        'omitted': {'paths': len(omitted), 'files': sum(rows[path][0] for path in omitted),
                    'bytes': sum(rows[path][1] for path in omitted),
                    'changed': sum(rows[path][2] for path in omitted) if compared else None},
    }


def work_share(stage):
    unclassified, other = stage['unclassified']['work_ms'], stage['other']['work_ms']
    return f'미분류 {unclassified:g} ms / 전체 {round(unclassified + other, 3):g} ms (병렬 작업 합산)'


def print_unclassified(collect, summary, limit=5):
    paths = summary['paths']
    if not paths:
        return
    changed = summary['changed']
    delta = ('비교한 기록 없음' if changed is None else
             f"추가 {changed['added']} · 수정 {changed['modified']} · 삭제 {changed['removed']}")
    print(f"미분류 입력 {summary['files']}개 {summary['bytes']}바이트 · 이번 지문 {collect['unclassified']['files']}개 · "
          f'지문 작업 {work_share(collect)} · 변경 {delta}')
    for row in paths[:limit]:
        note = '' if row['changed'] is None else f" · 변경 {row['changed']}개"
        print(f"  {row['path']}: {row['files']}개 {row['bytes']}바이트 · 작업 {row['collect_work_ms']:g} ms{note} · "
              f"같은 폴더의 등록 입력 {row['registered']}개")
    if remaining := len(paths[limit:]) + summary['omitted']['paths']:
        print(f'  외 {remaining}개 폴더')
    print('  어느 명세의 inputs에도 없어 바뀌면 모든 묶음을 선택합니다. 검사가 읽는 파일은 그 명세의 inputs에 등록하세요', flush=True)


def environment(data):
    env = {key: os.environ[key] for key in (*BASE_ENV, *data.get('env', [])) if key in os.environ}
    env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    return env


def expand_inputs(paths, files):
    for path in paths:
        if path in files.names:
            yield path
        else:
            children = files.under(path)
            if not children:
                raise ValueError(f'입력 파일 또는 디렉터리 누락: {path}')
            yield from children


def implicit_inputs(folder, files):
    own = folder.as_posix() + '/'
    if folder.is_relative_to(PROPERTIES):
        return {own + 'manifest.json'}
    return set(files.under(own)) - {own + 'SKILL.md', own + 'coverage.json'}


def inputs(folder, data, files):
    if (folder / 'manifest.json').as_posix() not in files.names:
        raise ValueError('실행 명세가 Git 작업 트리의 수집 범위에 없습니다')
    selected = implicit_inputs(folder, files)
    selected.update(expand_inputs((MANIFEST_SCHEMA.as_posix(), *data['inputs']), files))
    files.require_link_targets(selected)
    return selected


def folder_suite_modules(argv, files):
    """Work-tree modules behind `formal_python.py [--no-reuse] --suite FOLDER --modules N …`.

    The adapter selects them when it runs. All must be inputs, so adding one cannot keep an earlier pass.
    """
    if argv[1:2] != ['scripts/formal_python.py']:
        return set()
    args = argv[3:] if argv[2:3] == ['--no-reuse'] else argv[2:]
    if args[:1] != ['--suite'] or args[2:3] != ['--modules']:
        return set()
    folder = Path(args[1])
    prefix = folder.as_posix() + '/'
    found = set()
    if not folder.is_absolute() and '..' not in folder.parts:
        for name in files.under(prefix):
            child = name[len(prefix):]
            if '/' not in child and child.startswith('test_') and child.endswith('.py'):
                found.add(name)
    # A linked or differently spelled folder would hide later additions from this check.
    if not found:
        raise ValueError(f'--suite 폴더는 test_*.py가 있는 저장소 상대 경로여야 합니다: {args[1]}')
    return found


def property_folders():
    folders = {path.parent for name in ('manifest.json', 'extended.json') for path in PROPERTIES.glob(f'*/{name}')}
    if any((PROPERTIES / name).exists() for name in ('manifest.json', 'extended.json')):
        folders.add(PROPERTIES)
    for folder in folders:
        if folder != PROPERTIES and not SUBSYSTEM.fullmatch(folder.name):
            raise ValueError(f'잘못된 서브시스템 이름: {folder.name}')
    return sorted(folders)


def property_group(folder, *, extended=False):
    root = 'properties-extended' if extended else 'properties'
    return (Path(root) / folder.relative_to(PROPERTIES)).as_posix()


def property_owners(required):
    """Read the checkout's basic plan without executing commands or resolving producer tools."""
    validator = manifest_validator()
    owners, commands = {}, {}
    for folder in property_folders():
        register_commands(manifest(folder, validator), property_group(folder), True, owners, commands)
    require_ids(required, owners.keys(), 'properties 필수 검사와 기본 명세')
    return owners


def register_commands(data, name, implementation, owners, commands):
    for check, argv in data['commands'].items():
        if check in owners:
            raise ValueError(f'{owners[check]}와 검사 ID 중복: {check}')
        owners[check] = name
        if implementation:
            key = tuple(argv)
            if key in commands:
                raise ValueError(f'동일한 속성 테스트 명령: {commands[key]}, {check}')
            commands[key] = check


def require_ids(expected, actual, where):
    if expected != actual:
        raise ValueError(f'{where} 불일치: 누락 {sorted(expected - actual)}, 미등록 {sorted(actual - expected)}')


def require_extension_ids(commands, base, required):
    if not required:
        return
    unknown = sorted(key for key in commands if key not in base or key not in required['properties'])
    if unknown:
        raise ValueError(f'extended.json: 같은 폴더의 기본 명세와 규칙 목록에 모두 등록해야 하는 검사 ID: {unknown}')


def _binary(tool):
    binary = shutil.which(tool)
    if not binary:
        raise ValueError(f'실행 도구 누락: {tool}')
    return binary


def native_command(argv, policy):
    mode = policy.get('native_inputs')
    if mode and (len(argv) < 5 or argv[1:4] != ['scripts/formal_native.py', mode, '--']):
        raise ValueError(f'native_inputs={mode}: scripts/formal_native.py {mode} -- 명령이 필요합니다')
    return mode


def tlc_isolated(argv):
    """An opt-in TLC command whose result may be reused. See tests/native/tlc_check.py."""
    return '--isolated' in argv and len(argv) > 1 and Path(argv[1]).name == 'tlc_check.py'


def tlc_java(env):
    """The real java of the manifest's environment. A shim could start a different JVM on each call."""
    found = shutil.which(env.get('JAVA') or 'java', path=env.get('PATH'))
    if found:
        java = Path(found).resolve()
        home = java.parent.parent
        if (java.name.lower() in ('java', 'java.exe') and java.parent.name == 'bin'
                and (home / 'release').is_file() and (home / 'lib/modules').is_file()):
            with java.open('rb') as stream:
                # PE, ELF and Mach-O: not a wrapper script.
                if stream.read(4).startswith((b'MZ', b'\x7fELF', b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe')):
                    return java
    raise ValueError(f'격리 TLC: JDK의 실제 java 실행 파일이 아닙니다: {found}. JAVA에 <JDK>/bin/java를 지정하세요')


def tlc_runtime(java):
    """The JDK files that can run TLC: launcher, libraries, modules and configuration."""
    home = java.parent.parent
    paths = [home / 'release']

    def fail(error):
        raise error

    for part in ('bin', 'lib', 'conf'):
        for folder, _, names in os.walk(home / part, followlinks=True, onerror=fail):
            # Avoid following a cycle in a linked JDK configuration directory.
            parent = Path(folder)
            if parent.resolve() in (p.resolve() for p in parent.parents if p.is_relative_to(home)):
                raise ValueError(f'격리 TLC: JDK의 순환 경로: {folder}')
            # The sources and the compiler's symbol table are large and no run loads them.
            paths.extend(parent / name for name in names if name not in ('src.zip', 'ct.sym'))
    paths.sort()
    with ThreadPoolExecutor(max_workers=4) as pool:
        hashes = pool.map(file_hash, paths)
        return str(java), digest([(path.relative_to(home).as_posix(), value) for path, value in zip(paths, hashes)])


def tlc_fingerprint(commands, env, runtimes, files):
    """What decides isolated TLC verdicts besides the manifest's declared inputs."""
    root = Path.cwd().resolve()
    models = {}
    for check, argv in commands:
        if len(argv) < 4 or not argv[2].endswith('.tla') or not argv[3].endswith('.cfg'):
            raise ValueError(f'{check}: --isolated 명령은 python …/tlc_check.py SPEC.tla CONFIG.cfg … 순서여야 합니다')
        for raw in argv[1:4]:
            path = root / raw
            if (path.resolve() != path or not path.is_relative_to(root) or path.is_relative_to(root / '.work')
                    or not path.is_file()):
                raise ValueError(f'{check}: 격리 TLC에는 프로젝트 안의 일반 파일이 필요합니다: {raw}')
        # A new sibling can shadow a previously resolved module even before the next observation.
        folder = (root / argv[2]).parent
        if folder.as_posix() not in models:
            siblings = {}
            for path in folder.glob('*.tla'):
                if path.is_symlink() or not path.is_file():
                    raise ValueError(f'{check}: 지역 모듈이 일반 파일이 아닙니다: {path}')
                siblings[path.name] = files.executable_hash(path)
            models[folder.as_posix()] = siblings
    jar = Path(env.get('TLA2TOOLS') or Path.home() / '.cache/tlaplus/v1.7.4/tla2tools.jar')
    try:
        java = tlc_java(env)
    except (OSError, ValueError) as error:
        runtime = str(error)  # An unsupported launcher is reported as not_run by the adapter.
    else:
        # Never turn an incomplete runtime scan into a reusable fingerprint.
        if java not in runtimes:
            runtimes[java] = tlc_runtime(java)
        runtime = runtimes[java]
    if jar not in runtimes:
        runtimes[jar] = file_hash(jar) if jar.is_file() else None
    return digest((models, runtimes[jar], runtime))


def snapshot(scope='formal', target=None, *, require_inventory=False, workspace=None, recheck=None):
    validator = manifest_validator()
    identity, required, contracts = execution_policy(require_inventory=require_inventory)
    if required and scope != 'all':
        _require_policies(contracts, required['formal' if scope == 'formal' else 'properties'])
    declared = {'formal': set(), 'properties': set()}
    files = workspace if workspace is not None else Workspace()
    plans, errors, owners, tools, runtimes = {}, {}, {}, {}, {}
    guides = set()
    models = design_folders(guides=guides)
    extended = scope == 'properties-extended'
    groups = ((property_group(folder, extended=extended), folder) for folder in property_folders())
    native = scope.startswith('properties')
    unknown = files.names - IGNORED
    for guide in guides:
        unknown.difference_update(files.under(guide.as_posix()))
    unregistered = set(files.under(PROPERTIES.as_posix()))
    commands = {}
    for name, folder in chain(models.items(), groups):
        implementation = folder.is_relative_to(PROPERTIES)
        try:
            data = manifest(folder, validator)
            declared['properties' if implementation else 'formal'].update(data['commands'])
            selected = inputs(folder, data, files)
            unknown.difference_update(selected)
            if implementation:
                unregistered.difference_update(selected)
                extra_path = folder / 'extended.json'
                if extra_path.exists():
                    # Classify extension inputs in every plan without adding them to the base fingerprint.
                    extra = manifest(folder, validator, 'extended.json')
                    extra_files = set(expand_inputs([extra_path.as_posix(), *extra['inputs']], files))
                    unknown.difference_update(extra_files)
                    unregistered.difference_update(extra_files)
                    if extended:
                        require_extension_ids(extra['commands'], data['commands'], required)
                        selected.update(extra_files)
                        files.require_link_targets(selected)
                        for field in ('tools', 'env'):
                            extra[field] = sorted(set(data.get(field, [])) | set(extra.get(field, [])))
                        data = extra
                elif extended:
                    continue
            else:
                unknown.difference_update({(folder / f).as_posix() for f in ('SKILL.md', 'coverage.json')})
            register_commands(data, name, implementation, owners, commands)
            if (implementation and scope == 'formal') or (not implementation and native) or (target and name != target):
                continue
            env = environment(data)
            for check, argv in data['commands'].items():
                policy = contracts.get(check, {}).get('policy', {})
                if 'review_inputs' in policy and (missing := set(policy['review_inputs']) - selected):
                    raise ValueError(f'{check}.review_inputs: 검사에 등록하지 않은 입력: {sorted(missing)}')
                if missing := folder_suite_modules(argv, files) - selected:
                    raise ValueError(f'{check}: --suite 폴더의 검사 파일을 inputs에 등록하세요: {sorted(missing)}')
                if native_command(argv, policy) and (argv[1] not in selected or argv[4] not in data.get('tools', [])):
                    raise ValueError(f'{check}: native_inputs를 쓰려면 {argv[1]}을 inputs에, {argv[4]}을 tools에 등록하세요')
            versions = {}
            for tool in [*(argv[0] for argv in data['commands'].values()), *data.get('tools', [])]:
                if tool not in tools:
                    binary = _binary(tool)
                    tools[tool] = digest((binary, files.executable_hash(Path(binary))))
                versions[tool] = tools[tool]
            if isolated := [(check, argv) for check, argv in data['commands'].items() if tlc_isolated(argv)]:
                versions['TLC 격리 실행'] = tlc_fingerprint(isolated, env, runtimes, files)
            plans[name] = (data, selected, env, versions)
        except (OSError, ValueError) as error:
            if not native or implementation:
                errors[name] = str(error)
    if required and not errors:
        axes = required if scope == 'all' else (scope.removesuffix('-extended'),)
        for axis in axes:
            require_ids(required[axis], declared[axis], f'{axis} 필수 검사와 기본 명세')
    if scope != 'formal' and unregistered and not errors:
        raise ValueError(f'미등록 속성 테스트 입력: {", ".join(sorted(unregistered))}')
    if not plans and not errors and not target:
        raise ValueError(f'{scope}: 실행할 검증 명세가 없습니다')
    files.prefetch(chain(unknown, *(selected for _, selected, _, _ in plans.values())))
    shared = SharedInputs(files, unknown, recheck)
    runner = digest([files.executable_hash(Path(__file__).with_name(script))
                     for script in ('formal.py', 'formal_workspace.py', 'formal_contract.py')])
    result = {}
    for name, (data, selected, env, versions) in plans.items():
        keys = {'files': {path: files[path] for path in sorted(selected)},
                '미분류 경로': shared.ref, '실행기': runner, '환경': digest(env), '도구': versions,
                'contracts': {key: contracts.get(key, {}) for key in data['commands']}}
        result[name] = (data['commands'], env, keys)
    return result, errors, shared, identity


def previous(name):
    try:
        entry = read(OUTPUT / name / 'last.json')
        if isinstance(entry, dict) and digest(entry.get('record')) == entry.get('digest'):
            return entry['record']
    except (OSError, ValueError):
        pass
    return None


def input_hashes(keys):
    # Compare declared files separately from tool, environment, rule and unclassified changes.
    sources = digest(keys['files'])
    common = digest({key: sources if key == 'files' else value for key, value in keys.items() if key != 'contracts'})
    return sources, {check: digest((common, check, contract)) for check, contract in keys['contracts'].items()}


def _review_hash(keys, check):
    # Use the same file snapshot as execution, never a second read after the command.
    paths = keys['contracts'][check].get('policy', {}).get('review_inputs')
    return digest({path: keys['files'][path] for path in paths}) if paths else None


def reason(plan, record, shared):
    commands, _, keys = plan
    if not record:
        return '유효한 결과 없음'
    old = record['inputs']
    if old['실행기'] != keys['실행기']:
        return '실행기'  # The runner also defines the record's format.
    changed = [key for key in keys if key not in ('files', '미분류 경로', 'contracts') and keys[key] != old[key]]
    changed.extend(path for path in sorted(keys['files'].keys() | old['files'].keys())
                   if keys['files'].get(path) != old['files'].get(path))
    unknown = shared.changes(old['미분류 경로'])
    if unknown is None:
        return '공통 입력 지문 누락 또는 손상'
    if unknown and not changed:
        # A failed check or a changed rule would run again anyway.
        shared.unclassified_reruns.update(
            check for check in commands
            if old['contracts'].get(check) == keys['contracts'][check]
            and record['results'].get(check, {}).get('status') == 'passed')
    changed.extend(f'미분류 {path}' for path in unknown)
    if changed:
        return ', '.join(changed[:5]) + (f' 외 {len(changed) - 5}개' if len(changed) > 5 else '')
    if record['results'].keys() != commands.keys():
        return '검사 결과 누락'
    sources, fingerprints = input_hashes(old)
    if any(item['run']['input_hash'] != fingerprints.get(check) or item['run'].get('sources_hash') != sources
           or item['run'].get('review_hash') != _review_hash(old, check)
           for check, item in record['results'].items()):
        return '실행 입력 지문 불일치'
    return ''


def reused_result(item, revision):
    # Only the new receipt adopts the catalog version. last.json retains the original execution.
    run = dict(item['run'], origin='reused')
    if run['revision'] != revision:
        run['source_revision'] = run['revision']
        run['revision'] = revision
    return dict(item, run=run)


def evidence_problem(item, revision, *, explicit=False, selecting=False):
    run = item['run']
    if run['revision'] != revision and not (selecting and run['revision'] and revision):
        return '검증 규칙 목록 버전 변경'
    if not run['observed'] and not explicit:
        return '입력 관찰 불완전'
    path = Path(item['evidence'])
    if not path.is_file() or file_hash(path) != run['log_hash']:
        return '실행 근거 누락 또는 손상'
    return ''


def current_results(revision, inventory_hash, *, explicit=False, complete=False):
    plans, errors, shared, identity = snapshot('all')
    if identity != (revision, inventory_hash):
        raise ValueError('현재 규칙 목록과 집계 목록의 버전 또는 지문이 다릅니다')
    if errors:
        raise ValueError(f'검증 범위 확인 불가: {errors}')
    result = {'revision': revision, 'results': {}, 'properties': {}}
    latest = {}
    stale = set()
    ci = ci_identity()
    for scope, axis in [('formal', 'results'), ('properties', 'properties')]:
        path = OUTPUT / f'{scope}.json'
        if path.is_file():
            batch = read(path)
            if not isinstance(batch, dict) or 'revision' not in batch or 'inventory_hash' not in batch:
                raise ValueError(f'{path}: revision과 inventory_hash가 있는 실행 결과 객체가 필요합니다')
            if batch.get('ci') != ci:
                raise ValueError(f'{path}: 현재 커밋 또는 CI 작업과 다른 실행 결과입니다')
            if (batch['revision'], batch['inventory_hash']) != identity:
                print(f'미실행 {scope}: 규칙 목록 버전 또는 지문 변경', file=sys.stderr)
                stale.add(axis)
                continue
            groups = None
            if scope == 'properties' and complete:
                groups = sorted(name for name in plans if not name.startswith('verify-'))
            latest.update(runner_batch(batch, scope, path, required_groups=groups))
    for name, plan in plans.items():
        axis = 'results' if name.startswith('verify-') else 'properties'
        if axis in stale:
            continue
        record = previous(name)
        why = reason(plan, record, shared)
        if why:
            print(f'미실행 {name}: {why}', file=sys.stderr)
            continue
        for check, item in record['results'].items():
            if record['inputs']['contracts'][check] != plan[2]['contracts'][check]:
                print(f'미실행 {check}: 검사 규칙 또는 조건 변경', file=sys.stderr)
                continue
            recent = latest.get(check)
            if recent and recent['run'].get('id') == item['run']['id']:
                if recent['run'].get('origin') == 'reused' and axis == 'results':
                    item = reused_result(item, revision)
                if recent != item:
                    raise ValueError(f'{check}: 마지막 실행 결과와 검사별 원본이 다릅니다')
            elif explicit:
                continue
            else:
                item['run']['origin'] = 'previous'
            if problem := evidence_problem(item, revision, explicit=explicit):
                print(f'미실행 {check}: {problem}', file=sys.stderr)
                continue
            result[axis][check] = item
    return result


def read_trace(path):
    if not path.exists():
        return set(), False
    trace = read(path)
    fields(trace, {'files', 'complete'}, set(), path)
    return set(strings(trace['files'], path)), trace['complete'] is True


def observed(path, selected):
    files, complete = read_trace(path)
    extra = files - selected.keys()
    if extra:
        raise ValueError(f'미등록 입력: {", ".join(sorted(extra))}')
    return complete


def adapter_result(tmp, check, code, contract):
    item = read(tmp / 'result.json')
    fields(item, {'check', 'status', 'collected', 'executed', 'skipped'}, RESULT_OPTIONS, check)
    validate_counts(item, check)
    if item.pop('check') != check or code != {'passed': 0, 'failed': 1, 'not_run': 2}[item['status']]:
        raise ValueError(f'{check}: 검사 ID 또는 종료 코드({code})와 결과 불일치')
    path = tmp / 'workload.json'
    try:
        details = validate_workload(read(path), check) if path.is_file() else None
    except (OSError, ValueError) as error:
        if item['status'] != 'failed':
            raise
        # A validated counterexample is independent of optional measurements.
        item['reason'] = f'{item.get("reason", "반례 발견")}; 통계 수집 오류: {error}'
        return item, None
    if item['status'] == 'passed':
        if problem := pass_problem(item, details or {}, contract):
            item.update(status='not_run', reason=problem)
    return item, details


def _stop_tree(proc):
    # Native adapters and build tools may still have workers holding the temporary files.
    if os.name == 'nt':
        taskkill = Path(os.environ['SystemRoot']) / 'System32/taskkill.exe'
        subprocess.run([taskkill, '/PID', str(proc.pid), '/T', '/F'], stdout=subprocess.DEVNULL)
        if proc.poll() is None:
            proc.kill()
    else:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait()


def invoke_command(argv, env, scope, check, tmp, stream, policy):
    # No process-wide environment changes: concurrent adapters own separate traces and scratch files.
    root = str(tmp)
    # PYTHONDONTWRITEBYTECODE alone still reads timestamp-valid caches beside the source.
    child = dict(env, TMPDIR=root, TMP=root, TEMP=root, PYTHONPYCACHEPREFIX=str(tmp / 'pycache'),
                 FORMAL_CHECK_ID=check, FORMAL_SCOPE=scope,
                 FORMAL_READS=str(tmp / 'reads.json'), FORMAL_RESULT=str(tmp / 'result.json'),
                 FORMAL_WORKLOAD=str(tmp / 'workload.json'))
    child.pop('FORMAL_FIXED_TIMING', None)
    if policy.get('kind') == 'test':
        child['FORMAL_FIXED_TIMING'] = '1'
    if 'test_ids' in policy or policy.get('kind') == 'test':
        child['FORMAL_COLLECT_IDS'] = '1'
    if 'required_predicates' in policy:
        child['FORMAL_COLLECT_PREDICATES'] = '1'
    child.pop('FORMAL_NATIVE_INPUTS', None)
    if mode := native_command(argv, policy):
        child['FORMAL_NATIVE_INPUTS'] = mode
    child.pop('FORMAL_TLC_JAVA', None)
    child.pop('FORMAL_TLC_ERROR', None)
    if tlc_isolated(argv):
        # The adapter runs the same JDK that the plan fingerprinted.
        try:
            child['FORMAL_TLC_JAVA'] = str(tlc_java(env))
        except (OSError, ValueError) as error:
            child['FORMAL_TLC_ERROR'] = str(error)
    timeout = policy.get('timeout_seconds')
    if timeout:
        child['PYTHONUNBUFFERED'] = '1'
    started = perf_counter_ns()
    # On Windows CreateProcess can otherwise prefer the parent's interpreter over PATH's venv.
    binary = _binary(argv[0])
    launching = perf_counter_ns()
    with subprocess.Popen(argv, executable=binary, env=child, stdout=stream, stderr=subprocess.STDOUT,
                          start_new_session=bool(timeout) and os.name != 'nt') as proc:
        spawned = perf_counter_ns()
        try:
            remaining = None if timeout is None else max(0, timeout - (perf_counter_ns() - started) / 1e9)
            code = proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            _stop_tree(proc)
            code = None
    elapsed = milliseconds(perf_counter_ns() - started)
    if timeout and elapsed > timeout * 1000 and code == 0:
        code = None
    return code, elapsed, milliseconds(spawned - launching)


def _timeout_result(tmp, log, limit):
    # Unfinished adapter output is diagnostic only, even if a worker wrote 'passed' before hanging.
    reason = f'검사 제한 시간 {limit}초 초과'
    with log.open('ab') as stream:
        stream.write(f'\n{reason}\n'.encode())
        for name in ('result.json', 'workload.json', 'reads.json'):
            path = tmp / name
            if path.is_file() and not path.is_symlink():
                stream.write(f'\n--- {name} (부분 기록) ---\n'.encode())
                with path.open('rb') as source:
                    shutil.copyfileobj(source, stream)
    return dict(status='not_run', collected=0, executed=0, skipped=0, reason=reason)


def run_check(task, *, pending, fingerprints, scope, run_id, revision):
    name, index, check = task
    commands, env, keys = pending[name]
    folder = OUTPUT / name
    log = folder / f'{index}.log'
    print(f'{name} · {check} 시작', flush=True)
    at = datetime.now(timezone.utc).isoformat()
    try:
        with tempfile.TemporaryDirectory(dir=folder) as directory:
            tmp = Path(directory).resolve()
            with log.open('wb') as stream:
                contract = keys['contracts'][check]
                code, elapsed, spawn = invoke_command(commands[check], env, scope, check, tmp, stream,
                                                      contract.get('policy', {}))
            invalid = False
            item = details = None
            try:
                if code is None:
                    item = _timeout_result(tmp, log, contract['policy']['timeout_seconds'])
                    complete = False
                else:
                    item, details = adapter_result(tmp, check, code, contract)
                    complete = observed(tmp / 'reads.json', keys['files'])
            except (OSError, ValueError) as error:
                invalid = True
                complete = False
                if item is not None and item['status'] == 'failed':
                    item['reason'] = f'{item.get("reason", "반례 발견")}; 결과 수집 오류: {error}'
                else:
                    item = dict(status='not_run', reason=f'결과 수집 오류: {error}', collected=0, executed=0, skipped=0)
            item['evidence'] = log.as_posix()
            sources, hashes = fingerprints[name]
            item['run'] = dict(id=run_id, at=at, revision=revision, scope=scope, origin='executed', observed=complete,
                               input_hash=hashes[check], sources_hash=sources, log_hash=file_hash(log),
                               duration_ms=elapsed, spawn_ms=spawn)
            if review := _review_hash(keys, check):
                item['run']['review_hash'] = review
            if scope == 'properties':
                # This runner already allocates one execution ID per batch. External workers may have their own IDs.
                item['run']['batch_id'] = run_id
            if details is not None:
                item['run']['workload'] = details
    except (OSError, ValueError) as error:
        print(f'{name} · {check} 결과 수집 오류: {error}', file=sys.stderr, flush=True)
        return None, True
    label = {'passed': '통과', 'failed': '실패', 'not_run': '미실행'}[item['status']]
    print(f'{name} · {check} {label} ({code}, {elapsed} ms): {log}', flush=True)
    if scope != 'formal' and details and 'cases' in details:
        cost = case_cost(details)
        discarded = '미측정' if cost['rejected'] is None else f"{cost['rejected']}건"
        if cost['rejection_percent'] is not None:
            discarded += f" ({cost['rejection_percent']:g}%)"
        timing = ('준비·판정 시간 미측정' if cost['setup_ms'] is None else
                  f"준비 {cost['setup_ms']:g} ms · 판정 {cost['judge_ms']:g} ms")
        generation = '미측정' if cost['generation_ms'] is None else f"{cost['generation_ms']:g} ms"
        print(f"{check}: 판정 {cost['cases']}건 · 생성기 거절 {discarded} · 입력 생성 {generation} · {timing}", flush=True)
    if 'reason' in item:
        print(f"{check}: {item['reason']}", flush=True)
    if not complete:
        print(f'{check}: 입력 관찰 불완전 · 재사용 및 자동 집계 제외', flush=True)
    return item, invalid


def execute(pending, scope, revision, workers, serial, errors, retained, executing):
    records, fingerprints, timeline = {}, {}, {}
    tasks = []
    for name, (commands, _, keys) in pending.items():
        folder = OUTPUT / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'last.json').unlink(missing_ok=True)
        records[name] = {'inputs': keys, 'results': {key: retained[key] for key in commands if key in retained}}
        fingerprints[name] = input_hashes(keys)
        # Log numbers are positions in the full manifest, even after partial selection.
        tasks.extend((name, index, check) for index, check in enumerate(commands, 1) if check not in retained)

    run_id = uuid4().hex

    def run(task):
        start = perf_counter_ns()
        item, invalid = run_check(task, pending=pending, fingerprints=fingerprints, scope=scope,
                                  run_id=run_id, revision=revision)
        return item, invalid, start, perf_counter_ns()

    def collect(group, results):
        for (name, _, check), (item, invalid, start, end) in zip(group, results, strict=True):
            timeline[check] = {'start_ms': milliseconds(start - executing), 'end_ms': milliseconds(end - executing)}
            if invalid:
                errors[name] = '결과 수집 오류'
            if item is not None:
                records[name]['results'][check] = item

    # A serial check is a barrier. Only the coordinator mutates records, in manifest order.
    if workers == 1:
        collect(tasks, map(run, tasks))
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for exclusive, segment in groupby(tasks, key=lambda task: task[2] in serial):
                group = list(segment)
                collect(group, map(run, group) if exclusive else pool.map(run, group))
    return records, timeline


def _save_counterexamples(records, inventory_hash, errors):
    """Keep validated failures from a rejected batch out of the receipt and reuse paths."""
    failures = {}
    for name, record in records.items():
        for check, item in record['results'].items():
            if item['status'] != 'failed':
                continue
            run = item['run']
            folder = OUTPUT / 'diagnostics' / run['id']
            # The next run overwrites numbered logs. Keep the exact log that explains this failure.
            log = folder / name / Path(item['evidence']).name
            log.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item['evidence'], log)
            failures[check] = dict(item, evidence=log.as_posix(), run=dict(run, origin='diagnostic'))
    if failures:
        path = folder / 'counterexamples.json'
        report = {'inventory_hash': inventory_hash, 'errors': errors, 'counterexamples': failures}
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(f'반례 진단 기록 (집계·재사용 불가): {path}', file=sys.stderr, flush=True)


def execution_policy(*, require_inventory=False):
    try:
        data, inventory_hash = read_inventory(INVENTORY)
    except FileNotFoundError:
        if require_inventory:
            raise ValueError(f'필수 검증 규칙 목록 누락: {INVENTORY}') from None
        return (None, None), {}, {}
    groups, required, contracts = catalog(data)
    # A sole named witness is mandatory even without protection. Its automatic row binding
    # changes the guard's report, not the command, evidence requirements or reuse key.
    for contract in contracts.values():
        if 'bindings' in contract:
            policy = contract['policy']
            if len(policy.get('required_predicates', policy.get('test_ids', ()))) == 1:
                del contract['bindings']
                contract.pop('protected', None)
    # A boundary inherits the parent rule's meaning. Sibling checks and the other axis do not.
    semantics = {key: {k: v for k, v in row.items() if k not in ('checks', 'bindings', 'coverage', 'note')}
                 for rows in groups['formal'].values() for key, row in rows.items()}
    for tables in groups.values():
        for rows in tables.values():
            for key, row in rows.items():
                if 'checks' not in row:
                    continue
                parent = key.partition('/')[0]
                meaning = digest((semantics[parent], semantics[key] if key != parent else None,
                                  row['coverage'], row.get('note')))
                for check in row['checks']:
                    contracts[check].setdefault('links', {})[key] = meaning
    # Bind the batch to the whole catalog, but keep reuse decisions local to each check.
    return (data['revision'], inventory_hash), required, contracts


def dispatch(args, *, workspace=None):
    receipt = OUTPUT / f'{args.scope}.json'
    if not args.plan:
        receipt.unlink(missing_ok=True)
    if args.scope == 'formal':
        target = design_target(args.subsystem, args.skill)
    else:
        target = f'{args.scope}/{args.subsystem}' if args.subsystem else None
    start = perf_counter_ns()
    previous_ns = workspace.elapsed_ns if workspace is not None else 0
    previous_files = workspace.hashed if workspace is not None else 0
    previous_bytes = workspace.bytes_hashed if workspace is not None else 0
    ci = ci_identity()
    plans, errors, shared, identity = snapshot(args.scope, target, require_inventory=args.require_inventory,
                                              workspace=workspace)
    revision, inventory_hash = identity
    if target and target not in plans and target not in errors:
        raise ValueError(f'알 수 없는 검증 대상: {target}')
    serial = set(args.serial)
    if serial:
        unknown = serial.difference(*(commands for commands, _, _ in plans.values()))
        if unknown:
            raise ValueError(f'선택 범위에 없는 단독 검사: {", ".join(sorted(unknown))}')
    axis = 'results' if args.scope == 'formal' else 'properties'
    batch = {'revision': revision, 'inventory_hash': inventory_hash, 'results': {}, 'properties': {}}
    if ci:
        batch['ci'] = ci
    for name, message in errors.items():
        print(f'실행 불가 {name}: {message}', file=sys.stderr)
    pending, reasons, retained = {}, {}, {}
    excluded_inputs = {}
    excluded = 0
    for name, plan in plans.items():
        if target or args.fresh:
            why = '강제 실행'
        elif errors:
            why = '실행 범위 불명 · 전체 실행'
        elif args.scope != 'formal' and not args.changed:
            why = '구현 속성 테스트'
        else:
            record = previous(name)
            why = reason(plan, record, shared)
            if not why:
                for item in record['results'].values():
                    why = evidence_problem(item, revision, selecting=True)
                    if why or item['status'] != 'passed':
                        why = why or '이전 검사 실패 또는 미실행'
                        break
            if not why:
                old = record['inputs']
                changed = [key for key, contract in plan[2]['contracts'].items() if old['contracts'][key] != contract]
                if changed:
                    why = '검사 규칙 또는 조건 변경: ' + ', '.join(changed)
                    if args.scope == 'formal' and old['미분류 경로'] == shared.ref:
                        for key, item in record['results'].items():
                            if old['contracts'][key] == plan[2]['contracts'][key]:
                                retained[key] = item
                                print(f'재사용 {key}: 입력 일치', flush=True)
        if why:
            print(f'실행 {name}: {why}', flush=True)
            pending[name] = plan
            reasons[name] = why
        elif args.changed:
            excluded += len(plan[0])
            excluded_inputs.update((check, item['run']['input_hash']) for check, item in record['results'].items())
            print(f'제외 {name}: 입력 일치 · 이번 실행 결과에 포함하지 않음', flush=True)
        else:
            print(f'재사용 {name}: 입력 일치', flush=True)
            for check, item in record['results'].items():
                batch[axis][check] = reused_result(item, revision)
    if args.changed and not pending and not errors:
        print('변경 없음: 실행 대상 0개 · 검사 통과가 아닙니다', flush=True)
    planned = perf_counter_ns()
    files = shared.files
    collect_ns = files.elapsed_ns - previous_ns
    collect_ms = milliseconds(collect_ns)
    plan_ms = milliseconds(planned - start - collect_ns)
    hashed = files.hashed - previous_files
    scheduled = sum(len(plan[0]) for plan in pending.values()) - len(retained)
    reused = len(batch[axis]) + len(retained)
    workers = min(args.jobs, scheduled)
    print(f'입력 {collect_ms} ms ({hashed}/{len(files.names)}개 지문 계산), 선정 {plan_ms} ms · '
          f'검사 예정 {scheduled}, 재사용 {reused}, 제외 {excluded}, 동시 실행 상한 {workers}', flush=True)
    # A snapshot shared with the previous scope was listed there.
    collected, work = input_stage(files, shared.shared, previous_files,
                                  0 if workspace is not None else files.list_ns, collect_ns)
    unclassified = unclassified_summary(shared, work)
    print_unclassified(collected, unclassified)
    if unclassified['rerun'] and unclassified['rerun']['checks']:
        print(f"미분류 변경만 입력 차이인 통과 검사 {unclassified['rerun']['checks']}개를 다시 선택", flush=True)
    if serial:
        print(f'단독 실행 지정: {", ".join(sorted(serial))}', flush=True)
    if args.plan:
        return (2 if errors else 0), None
    if args.scope != 'formal':
        mode = 'subsystem' if target else 'all'
        if args.changed:
            mode = 'changed' if pending else 'no_changes'
        batch['selection'] = {'mode': mode, 'groups': sorted(pending)}
    executing = perf_counter_ns()
    if pending:
        records, timeline = execute(pending, args.scope, revision, workers, serial, errors, retained, executing)
    finished = perf_counter_ns()
    checked = finished
    if pending:
        try:
            after, issues, refreshed, after_identity = snapshot(args.scope, target, recheck=shared,
                                                               require_inventory=args.require_inventory)
            if plans != after or issues.keys() - errors.keys() or after_identity != identity or ci_identity() != ci:
                raise ValueError('검증 중 입력이 바뀌었습니다. 정상 실행 근거를 저장하지 않습니다')
        except (OSError, ValueError) as error:
            _save_counterexamples(records, inventory_hash, {**errors, 'recheck': str(error)})
            raise
        checked = perf_counter_ns()
        if errors:
            _save_counterexamples(records, inventory_hash, errors)
        shared.save()
        for name, record in records.items():
            if name in errors:
                continue
            require_ids(pending[name][0].keys(), record['results'].keys(), f'{name} 명세와 수집 결과')
            path = OUTPUT / name / 'last.json'
            entry = {'record': record, 'digest': digest(record)}
            path.write_text(json.dumps(entry, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            for check in pending[name][0]:
                item = record['results'][check]
                batch[axis][check] = reused_result(item, revision) if check in retained else item
    if errors:
        return 2, None
    total = scheduled + reused + excluded
    rate = round(100 * reused / total, 2) if axis == 'results' and total else None
    execute_ms = milliseconds(finished - executing) if pending else 0
    recheck_ms = milliseconds(checked - finished)
    rechecked = None
    if pending:
        rechecked, work = input_stage(refreshed.files, shared.shared, 0,
                                      refreshed.files.list_ns, refreshed.files.elapsed_ns)
        for row in unclassified['paths']:
            row['recheck_work_ms'] = milliseconds(work[row['path']])
    if rerun := unclassified['rerun']:
        rerun['check_ms'] = round(sum(
            record['results'][check]['run']['duration_ms']
            for record in (records.values() if pending else ())
            for check in shared.unclassified_reruns & record['results'].keys()), 3)
    batch['metrics'] = {
        'collect_ms': collect_ms, 'plan_ms': plan_ms, 'execute_ms': execute_ms, 'recheck_ms': recheck_ms,
        'files': len(files.names), 'hashed_files': hashed, 'hashed_bytes': files.bytes_hashed - previous_bytes,
        'shared_snapshot': workspace is not None,
        'recheck_collect_ms': milliseconds(refreshed.files.elapsed_ns) if pending else 0,
        'recheck_hashed_files': refreshed.files.hashed if pending else 0,
        'recheck_hashed_bytes': refreshed.files.bytes_hashed if pending else 0,
        'executed': scheduled, 'reused': reused, 'excluded': excluded, 'reuse_percent': rate,
        'target': target, 'selection_percent': round(100 * scheduled / total, 2) if total else None,
        'elapsed_ms': milliseconds(perf_counter_ns() - start),
        'jobs': workers, 'serial': sorted(serial), 'timeline': timeline if pending else {},
        'reasons': reasons, 'unclassified_changes': sorted(shared.changed),
        'input_cost': {'collect': collected, 'recheck': rechecked, 'unclassified': unclassified},
    }
    if args.scope == 'properties' and not target:
        # Bind even a no-change measurement to the full input plan. Excluded checks are not pass evidence.
        excluded_inputs.update((check, item['run']['input_hash']) for check, item in batch[axis].items())
        batch['metrics']['plan_hash'] = digest(excluded_inputs)
    receipt.write_text(json.dumps(batch, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    label = '해당 없음' if rate is None else f'{rate}%'
    print(f'검사 실행 {execute_ms} ms, 입력 재대조 {recheck_ms} ms · 설계 재사용률 {label}', flush=True)
    if rechecked:
        print(f"재대조 입력: 경로 열거 {rechecked['list_ms']:g} ms · 지문 경과 {rechecked['read_wall_ms']:g} ms · "
              f'지문 작업 {work_share(rechecked)}', flush=True)
    if rerun and rerun['checks']:
        print(f"미분류 변경만 입력 차이였던 검사 {rerun['checks']}개의 검사 시간 합 {rerun['check_ms']:g} ms", flush=True)
    statuses = {item['status'] for item in batch[axis].values()}
    status = 2 if 'not_run' in statuses else int('failed' in statuses)
    return status, refreshed.files if pending else files


def _require_policies(contracts, checks=None):
    for check in sorted(contracts if checks is None else checks):
        if problem := policy_problem(contracts[check]):
            raise ValueError(f'{check}: {problem}')


def run_required(args, *, preflight=None):
    """Check both axes before starting either one, then run all basic implementation tests."""
    data, inventory_hash = read_inventory(INVENTORY)
    groups, required, contracts = catalog(data)
    if not any(required.values()):
        raise ValueError('규칙 목록에 연결한 필수 검사가 없습니다')
    serial = serial_checks(args.serial, required)
    _require_policies(contracts)
    if preflight:
        preflight(args, data, groups)
    # Only the adjacent post-design / pre-implementation boundary has no intervening project command.
    workspace = None
    for scope, checks in required.items():
        if not checks:
            continue
        print(f'{scope} 필수 검사 시작', flush=True)
        options = argparse.Namespace(scope=scope, jobs=args.jobs, serial=serial & checks, require_inventory=True,
                                     plan=False, changed=False, fresh=False, subsystem=None, skill=None)
        status, workspace = dispatch(options, workspace=workspace)
        if status:
            print(f'{scope} 필수 검사 실패', flush=True)
            return status
        print(f'{scope} 필수 검사 통과', flush=True)
    if file_hash(INVENTORY) != inventory_hash:
        raise ValueError('필수 검사 중 규칙 목록이 바뀌었습니다')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', action='store_true', help='검증기를 실행하지 않고 선정 이유 표시')
    parser.add_argument('--require-inventory', action='store_true', help='채택된 formal-coverage.json 없이 실행하지 않음')
    parser.add_argument('--jobs', type=int, default=1, help='독립 검사 동시 실행 상한 (1~32, 기본 1)')
    parser.add_argument('--serial', action='append', default=[], metavar='ID', help='앞선 검사가 끝난 뒤 단독 실행할 검사 ID')
    parser.add_argument('--fresh', action='store_true', help='통과 결과를 재사용하지 않고 실행')
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--skill', help='설계 검증 묶음 ID로 강제 실행 (예: verify-orders)')
    selection.add_argument('--changed', action='store_true', help='영향받은 구현 서브시스템만 실행')
    selection.add_argument('--subsystem', help='지정한 서브시스템만 실행 (예: orders)')
    parser.add_argument('--scope', choices=('formal', 'properties', 'properties-extended', 'required'), default='formal')
    args = parser.parse_args(argv)
    if not 1 <= args.jobs <= 32:
        parser.error('--jobs는 1~32 사이 정수여야 합니다')
    if args.scope != 'formal' and (args.skill or args.fresh):
        parser.error('속성 테스트에는 --subsystem 또는 --changed를 사용하세요')
    if args.scope == 'formal' and args.changed:
        parser.error('설계 검증은 기본적으로 변경분을 실행합니다. 강제 실행은 --subsystem 또는 --fresh를 사용하세요')
    if args.scope == 'required' and (args.plan or args.changed or args.subsystem):
        parser.error('필수 검사에는 계획·부분 선택 옵션을 쓸 수 없습니다')
    try:
        return run_required(args) if args.scope == 'required' else dispatch(args)[0]
    except (OSError, ValueError) as error:
        print(f'formal: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
