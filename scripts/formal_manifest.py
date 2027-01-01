# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Generate or check a v1 execution manifest without publishing verification results."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
import formal
from formal_contract import FORMAL, PROJECT_SKILLS, design_folders, design_group


def scope_for(path):
    if path.anchor or '..' in path.parts or path.is_symlink() or path.resolve() != Path.cwd().resolve() / path:
        raise ValueError('명세는 연결 경로가 아닌 저장소 안의 상대 경로로 지정하세요')
    if path.name == 'manifest.json' and path.parent.parent in (FORMAL, PROJECT_SKILLS):
        design_group(path.parent)
        return 'formal'
    if re.fullmatch(r'tests/properties/(?:[A-Za-z0-9][A-Za-z0-9_-]*/)?(manifest|extended)\.json', path.as_posix()):
        return 'properties' if path.name == 'manifest.json' else 'properties-extended'
    raise ValueError(f'기본 실행기가 찾을 수 없는 명세 경로: {path}')


def check_commands(path, data, validator):
    # Extended checks can reuse a base check ID, but not another extended check's ID.
    owners, commands = {}, {}
    implementation = path.is_relative_to(formal.PROPERTIES)
    models = design_folders(registering=None if implementation else path.parent)
    paths = [folder / 'manifest.json' for folder in models.values()]
    paths.extend(folder / path.name for folder in formal.property_folders())
    for other in paths:
        if other != path and other.is_file():
            existing = formal.manifest(other.parent, validator, other.name)
            formal.register_commands(existing, other, other.is_relative_to(formal.PROPERTIES), owners, commands)
    formal.register_commands(data, path, implementation, owners, commands)


def observe(commands, env, scope, contracts, *, partial):
    parent = Path('.work/tmp')
    parent.mkdir(parents=True, exist_ok=True)
    for check, argv in commands.items():
        print(f'입력 관찰: {check}', flush=True)
        with tempfile.TemporaryDirectory(dir=parent, prefix='formal-manifest-') as directory:
            tmp = Path(directory).resolve()
            contract = contracts.get(check, {})
            code, _, _ = formal.invoke_command(argv, env, scope, check, tmp, None, contract.get('policy', {}))
            if code is None:
                raise ValueError(f'{check}: 관찰 검사 제한 시간 {contract["policy"]["timeout_seconds"]}초 초과')
            item, _ = formal.adapter_result(tmp, check, code, contract)
            if item['status'] != 'passed':
                raise ValueError(f'{check}: 관찰 실행이 통과하지 않았습니다 ({item.get("reason", item["status"])})')
            paths, complete = formal.read_trace(tmp / 'reads.json')
            if not complete:
                if not partial or not paths or argv[1:2] != ['scripts/formal_native.py']:
                    raise ValueError(f'{check}: 입력 관찰 불완전. 실제 의존성을 --input으로 등록하세요')
                print(f'{check}: 일부 입력만 관찰했습니다. 나머지는 --input으로 등록하세요', file=sys.stderr)
            yield from paths


def generate(args, scope, old, validator):
    path = args.path
    base = formal.manifest(path.parent, validator) if scope == 'properties-extended' else {}
    commands = old.get('commands', {})
    if args.commands:
        commands = formal.read(args.commands)
    elif args.add is not None:
        if len(args.add) < 2:
            raise ValueError('--add 뒤에 검사 ID와 실행 명령이 필요합니다')
        if {'--check', '--observe', '--observe-partial', '--commands', '--add'} & set(args.add[1:]):
            raise ValueError('--add는 마지막 옵션입니다. 명령의 인수와 겹치면 --commands를 사용하세요')
        commands = {**commands, args.add[0]: args.add[1:]}
    data = {'schema_version': 1, **old, 'commands': commands, 'inputs': [*old.get('inputs', [])]}
    formal.validate_manifest(data, path, validator)
    removed = old.get('commands', {}).keys() - commands.keys()
    if removed:
        raise ValueError(f'기존 검사를 자동 삭제하지 않습니다. 원본과 대조하세요: {sorted(removed)}')
    check_commands(path, data, validator)
    observing = args.observe or args.observe_partial
    if base or observing:
        _, required, contracts = formal.execution_policy(require_inventory=observing and args.require_inventory)
        if base:
            formal.require_extension_ids(commands, base['commands'], required)
        elif required and (unknown := commands.keys() - required[scope]):
            raise ValueError(f'{scope}: 규칙 목록에 없는 검사: {sorted(unknown)}')

    files = formal.Workspace()
    if path.as_posix() not in files.names:
        ignored = subprocess.run(['git', 'check-ignore', '-q', '--', path]).returncode
        if ignored != 1:
            raise ValueError(f'Git 작업 트리에 포함할 수 없는 명세: {path}')
    tools = set(args.tool)
    candidates = set()
    for argv in commands.values():
        # Only exact file arguments are evidence. Never guess directories from option values.
        candidates.update(arg for arg in argv if arg in files.names)
        if len(argv) > 1 and argv[1] in ('scripts/formal_python.py', 'scripts/formal_native.py'):
            candidates.add(argv[1])
            if argv[1] == 'scripts/formal_python.py':
                entry = 3 if argv[2:3] == ['--no-reuse'] else 2
                if len(argv) <= entry:
                    raise ValueError('Python 검사 파일이 필요합니다')
                if argv[entry] == '--suite':
                    if scope == 'formal':
                        raise ValueError('--suite는 구현 속성 검사에만 쓸 수 있습니다')
                    if argv[1] not in files.names:
                        raise ValueError(f'Git 작업 트리에 없는 명령 입력: {argv[1]}')
                    from formal_python import suite_files
                    modules, _ = suite_files(argv[entry + 1:])
                    candidates.update(Path(file).as_posix() for file in modules)
                else:
                    candidates.add(Path(argv[entry]).as_posix())
            else:
                if len(argv) < 5 or argv[2] not in ('rust', 'node', 'junit', 'go') or argv[3] != '--':
                    raise ValueError('네이티브 어댑터 종류와 -- 뒤의 도구 명령을 확인하세요')
                tools.add(argv[4])

    for key, values in [('inputs', args.input), ('tools', tools), ('env', args.env)]:
        additions = set(values).difference(base.get(key, []), data.get(key, []))
        if additions:
            data[key] = [*data.get(key, []), *sorted(additions)]
    formal.validate_manifest(data, path, validator)
    included = formal.implicit_inputs(path.parent, files)
    included.add(path.as_posix())
    included.update(formal.expand_inputs([formal.MANIFEST_SCHEMA.as_posix(), *base.get('inputs', []),
                                          *data['inputs']], files))
    missing = candidates - files.names
    if missing:
        raise ValueError(f'Git 작업 트리에 없는 명령 입력: {sorted(missing)}')
    if observing:
        env = formal.environment({'env': [*base.get('env', []), *data.get('env', [])]})
        candidates.update(observe(commands, env, scope, contracts, partial=args.observe_partial))
        missing = candidates - files.names
        if missing:
            raise ValueError(f'Git 작업 트리에 없는 관찰 입력: {sorted(missing)}')
    data['inputs'].extend(sorted(candidates - included))
    included.update(candidates)
    files.require_link_targets(included)
    return formal.validate_manifest(data, path, validator)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('path', type=Path, help='생성·갱신할 manifest.json 또는 extended.json')
    parser.add_argument('--check', action='store_true', help='명세를 쓰지 않고 차이가 있으면 1 반환')
    parser.add_argument('--require-inventory', action='store_true', help='입력 관찰 시 formal-coverage.json 필수')
    observation = parser.add_mutually_exclusive_group()
    observation.add_argument('--observe', action='store_true', help='실제로 검사 명령을 실행해 읽은 입력 수집')
    observation.add_argument('--observe-partial', action='store_true', help='네이티브 명령에서 관찰된 일부 입력도 추가')
    for key in ('input', 'tool', 'env'):
        parser.add_argument(f'--{key}', action='append', default=[], help='추가할 경로·도구·환경 변수 이름 (반복 가능)')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--commands', type=Path, help='빌드 도구가 내보낸 검사 ID별 인수 배열 JSON')
    source.add_argument('--add', nargs=argparse.REMAINDER, help='마지막에 지정: 검사 ID 실행 파일 [인수 ...]')
    # argparse treats the adapter's literal "--" as its own delimiter even after REMAINDER.
    argv = sys.argv[1:] if argv is None else argv
    if '--add' in argv:
        start = argv.index('--add') + 1
        args = parser.parse_args(argv[:start])
        args.add.extend(argv[start:])
    else:
        args = parser.parse_args(argv)
    path = args.path
    try:
        scope = scope_for(path)
        validator = formal.manifest_validator()
        old = formal.manifest(path.parent, validator, path.name) if path.exists() else {}
        data = generate(args, scope, old, validator)
        if data == old and list(data['commands']) == list(old['commands']):
            print(f'명세 일치: {path}')
            return 0
        if args.check:
            print(f'명세 생성 또는 갱신 필요: {path}', file=sys.stderr)
            return 1
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as directory:
            tmp = Path(directory) / path.name
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
            tmp.replace(path)
        print(f'명세 저장: {path} (검사 {len(data["commands"])}개, 명시 입력 {len(data["inputs"])}개)')
        return 0
    except (OSError, ValueError) as error:
        print(f'formal-manifest: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
