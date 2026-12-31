# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Select verification skills by their inputs, not by the model's sync commit."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError

sys.dont_write_bytecode = True
from formal_coverage import fields, read, text


SKILLS = Path('.agents/skills')
MANIFEST_SCHEMA = Path('docs/templates/formal-manifest.v1.schema.json')
OUTPUT = Path('.work/reports/formal')
BASE_ENV = ('PATH', 'SystemRoot', 'COMSPEC', 'PATHEXT', 'TEMP', 'TMP', 'TMPDIR', 'HOME', 'USERPROFILE', 'LANG')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def file_hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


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


def manifest(folder, validator):
    path = folder / 'manifest.json'
    data = read(path)
    try:
        validator.validate(data)
    except ValidationError as error:
        # Do not echo arguments or accidentally supplied environment values.
        detail = error.message if error.validator in ('required', 'additionalProperties') else error.validator
        raise ValueError(f'{path} {error.json_path}: 실행 명세 v1 규격 위반 ({detail})') from error
    return data


def workspace():
    listing = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
                             stdout=subprocess.PIPE)
    if listing.returncode:
        raise ValueError('Git 작업 트리의 입력 목록을 확인하지 못했습니다')
    files = {}
    for raw in listing.stdout.split(b'\0'):
        if not raw:
            continue
        name = raw.decode('utf-8')
        path = Path(name)
        if path.parts[0] == '.work' or not path.exists():
            continue
        if path.is_symlink() and path.resolve().is_relative_to(Path.cwd()):
            files[name] = digest(os.readlink(path))
        elif not path.is_symlink() and path.is_file():
            files[name] = file_hash(path)
        else:
            raise ValueError(f'검증 입력 범위를 확인할 수 없습니다: {name}')
    return files


def environment(data):
    env = {key: os.environ[key] for key in (*BASE_ENV, *data.get('env', [])) if key in os.environ}
    env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    return env


def inputs(folder, data, files):
    own = folder.as_posix() + '/'
    selected = {name for name in files if name.startswith(own) and name not in (own + 'SKILL.md', own + 'coverage.json')}
    if own + 'manifest.json' not in selected:
        raise ValueError('실행 명세가 Git 작업 트리의 수집 범위에 없습니다')
    for path in (MANIFEST_SCHEMA.as_posix(), *data['inputs']):
        if path in files:
            selected.add(path)
        else:
            prefix = path.rstrip('/') + '/'
            children = {name for name in files if name.startswith(prefix)}
            if not children:
                raise ValueError(f'입력 파일 또는 디렉터리 누락: {path}')
            selected.update(children)
    return {name: files[name] for name in sorted(selected)}


def snapshot():
    validator = manifest_validator()
    files = workspace()
    plans, errors, owners, tools = {}, {}, {}, {}
    for folder in sorted(SKILLS.glob('verify-*')):
        if not folder.is_dir():
            continue
        try:
            data = manifest(folder, validator)
            selected = inputs(folder, data, files)
            for check in data['commands']:
                if check in owners:
                    raise ValueError(f'{owners[check]}와 검사 ID 중복: {check}')
                owners[check] = folder.name
            env = environment(data)
            versions = {}
            for name in [*(argv[0] for argv in data['commands'].values()), *data.get('tools', [])]:
                if name not in tools:
                    binary = shutil.which(name)
                    if not binary:
                        raise ValueError(f'실행 도구 누락: {name}')
                    tools[name] = digest((binary, file_hash(Path(binary))))
                versions[name] = tools[name]
            plans[folder.name] = (data, selected, env, versions)
        except (OSError, ValueError) as error:
            errors[folder.name] = str(error)
    if not plans and not errors:
        raise ValueError(f'{SKILLS}/verify-* 검증 스킬이 없습니다')
    # Anything not accounted for might be a new entry point or an undeclared dependency.
    unknown = files.keys() - {'README.md', 'formal-coverage.json'}
    for name, (_, selected, _, _) in plans.items():
        prefix = (SKILLS / name).as_posix()
        unknown.difference_update(selected, {f'{prefix}/SKILL.md', f'{prefix}/coverage.json'})
    shared = {name: files[name] for name in sorted(unknown)}
    runner = file_hash(Path(__file__))
    result = {}
    for name, (data, selected, env, versions) in plans.items():
        keys = {'files': selected, '미분류 경로': shared, '실행기': runner, '환경': digest(env), '도구': versions}
        result[name] = (data['commands'], env, keys)
    return result, errors


def previous(name):
    try:
        entry = read(OUTPUT / name / 'last.json')
        if isinstance(entry, dict) and digest(entry.get('record')) == entry.get('digest'):
            return entry['record']
    except (OSError, ValueError):
        pass
    return None


def reason(plan, record):
    commands, _, keys = plan
    if not record:
        return '유효한 결과 없음'
    old = record['inputs']
    if old['실행기'] != keys['실행기']:
        return '실행기'  # The runner also defines the record's format.
    changed = [key for key in keys if key not in ('files', '미분류 경로') and keys[key] != old[key]]
    changed.extend(path for path in sorted(keys['files'].keys() | old['files'].keys())
                   if keys['files'].get(path) != old['files'].get(path))
    now, before = keys['미분류 경로'], old['미분류 경로']
    for path in sorted(now.keys() | before.keys()):
        # Another skill may have declared the path since; only its content matters then.
        declared = path not in now and Path(path).is_file()
        if before.get(path) != (file_hash(Path(path)) if declared else now.get(path)):
            changed.append(f'미분류 {path}')
    if changed:
        return ', '.join(changed[:5]) + (f' 외 {len(changed) - 5}개' if len(changed) > 5 else '')
    if record['results'].keys() != commands.keys():
        return '검사 결과 누락'
    for item in record['results'].values():
        if item['status'] != 'not_run':
            path = Path(item['evidence'])
            if not path.is_file() or file_hash(path) != item['hash']:
                return '실행 근거 누락 또는 손상'
    return ''


def current_results(revision):
    plans, errors = snapshot()
    if errors:
        raise ValueError(f'검증 범위 확인 불가: {errors}')
    results = {}
    for name, plan in plans.items():
        record = previous(name)
        why = reason(plan, record)
        if why or not record['complete']:
            print(f'미실행 {name}: {why or "입력 관찰 불완전"}', file=sys.stderr)
            continue
        for check, item in record['results'].items():
            results[check] = {'status': item['status'], 'evidence': item['evidence']}
    return {'revision': revision, 'results': results}


def observed(path, selected):
    if not path.exists():
        return False
    trace = read(path)
    fields(trace, {'files', 'complete'}, set(), path)
    extra = set(strings(trace['files'], path)) - selected.keys()
    if extra:
        raise ValueError(f'미등록 입력: {", ".join(sorted(extra))}')
    return trace['complete'] is True


def run(name, plan):
    commands, env, keys = plan
    folder = OUTPUT / name
    folder.mkdir(parents=True, exist_ok=True)
    # Invalidate first, including on an interrupted forced rerun of the same inputs.
    (folder / 'last.json').unlink(missing_ok=True)
    results = {}
    complete = True
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        for index, (check, argv) in enumerate(commands.items(), 1):
            trace = Path(tmp).resolve() / f'{index}.json'
            log = folder / f'{index}.log'
            print(f'{name} · {check} 시작', flush=True)
            with log.open('wb') as stream:
                proc = subprocess.run(argv, env=dict(env, FORMAL_READS=str(trace)), stdout=stream, stderr=subprocess.STDOUT)
            complete &= observed(trace, keys['files'])
            if proc.returncode in (0, 1):
                status = 'passed' if not proc.returncode else 'failed'
                results[check] = {'status': status, 'evidence': log.as_posix(), 'hash': file_hash(log)}
            else:
                results[check] = {'status': 'not_run', 'evidence': f'종료 코드 {proc.returncode}: {log}'}
            label = '실패' if proc.returncode else '통과'
            print(f'{name} · {check} {label} ({proc.returncode}): {log}', flush=True)
    if not complete:
        print(f'{name}: 입력 관찰 불완전 · 재사용 및 자동 집계 제외', flush=True)
    return {'inputs': keys, 'results': results, 'complete': complete}


def dispatch(args):
    plans, errors = snapshot()
    if args.skill and args.skill not in plans and args.skill not in errors:
        raise ValueError(f'알 수 없는 검증 스킬: {args.skill}')
    for name, message in errors.items():
        print(f'실행 불가 {name}: {message}', file=sys.stderr)
    pending = {}
    for name, plan in plans.items():
        if args.skill and name != args.skill:
            continue
        record = previous(name)
        if args.skill or args.fresh:
            why = '강제 실행'
        elif errors:
            why = '실행 범위 불명 · 전체 실행'
        else:
            why = reason(plan, record)
        if not why and (not record['complete'] or any(r['status'] != 'passed' for r in record['results'].values())):
            why = '이전 검사 실패 또는 입력 관찰 불완전'
        if why:
            print(f'실행 {name}: {why}', flush=True)
            pending[name] = plan
        else:
            print(f'재사용 {name}: 입력 일치', flush=True)
    if args.plan:
        return 2 if errors else 0
    records = {}
    for index, (name, plan) in enumerate(pending.items(), 1):
        print(f'{index}/{len(pending)} {name} 시작', flush=True)
        try:
            records[name] = run(name, plan)
        except (OSError, ValueError) as error:
            print(f'{name} 실패: {error}', file=sys.stderr)
            errors[name] = str(error)
    if pending:
        after, issues = snapshot()
        if plans != after or issues.keys() - errors.keys():
            raise ValueError('검증 중 입력이 바뀌었습니다. 결과를 저장하지 않습니다')
        for name, record in records.items():
            path = OUTPUT / name / 'last.json'
            entry = {'record': record, 'digest': digest(record)}
            path.write_text(json.dumps(entry, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if errors:
        return 2
    return int(any(item['status'] != 'passed' for rec in records.values() for item in rec['results'].values()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', action='store_true', help='검증기를 실행하지 않고 선정 이유 표시')
    parser.add_argument('--fresh', action='store_true', help='통과 결과를 재사용하지 않고 실행')
    parser.add_argument('--skill', help='지정한 스킬만 강제 실행')
    try:
        return dispatch(parser.parse_args(argv))
    except (OSError, ValueError) as error:
        print(f'formal: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
