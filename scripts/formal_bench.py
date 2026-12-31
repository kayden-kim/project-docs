# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Measure the runner's input scan without executing or writing anything in the target repository."""

import argparse
from contextlib import chdir
import json
from pathlib import Path
import subprocess
import sys
from time import perf_counter_ns

sys.dont_write_bytecode = True
import formal


def scan(step, sample):
    print(f'{step}/2 경로 열거 시작', file=sys.stderr, flush=True)
    start = perf_counter_ns()
    tree = formal.Workspace()
    listed = perf_counter_ns()
    count = len(tree.names)
    if not count:
        raise ValueError('측정할 파일이 없습니다')
    paths = sorted(tree.names)
    if sample and sample < count:
        # Pick the middle of each equal-sized interval, not just the first directory.
        paths = [paths[(2 * n + 1) * count // (2 * sample)] for n in range(sample)]
    print(f'{step}/2 전체 {count}개 중 {len(paths)}개 지문 계산 시작', file=sys.stderr, flush=True)
    for path in paths:
        tree[path]
    done = perf_counter_ns()
    print(f'{step}/2 지문 계산 완료', file=sys.stderr, flush=True)
    return tree, paths, {'list_ms': formal.milliseconds(listed - start), 'hash_ms': formal.milliseconds(done - listed),
                         'total_ms': formal.milliseconds(done - start), 'files': count,
                         'hashed_files': tree.hashed, 'hashed_bytes': tree.bytes_hashed}


def impact(tree, paths, validator):
    """Count explicit input owners, not predicted passes, cache hits or wall time."""
    unknown = set(paths) - tree.names
    if unknown:
        raise ValueError(f'측정 범위에 없는 파일: {sorted(unknown)}')
    owners = {path: {'groups': 0, 'commands': 0} for path in paths}
    groups = commands = 0
    folders = [p.parent for p in formal.SKILLS.glob('verify-*/manifest.json')]
    for folder in [*folders, *formal.property_folders()]:
        data = formal.manifest(folder, validator)
        selected = formal.inputs(folder, data, tree)
        groups += 1
        commands += len(data['commands'])
        for path in owners.keys() & selected:
            owners[path]['groups'] += 1
            owners[path]['commands'] += len(data['commands'])
    if not groups:
        raise ValueError('--change에는 v1 기본 실행 명세가 필요합니다')
    return {'groups': groups, 'commands': commands, 'owners': owners}


def measure(root, paths, sample=None):
    if sample is not None and sample < 1:
        raise ValueError('--sample에는 양의 정수가 필요합니다')
    # Validate manifests with the template's schema, not code or schemas loaded from the measured checkout.
    validator = formal.manifest_validator() if paths else None
    with chdir(root):
        if not Path('.git').exists():
            raise ValueError('Git 작업 트리 루트가 필요합니다')
        head = subprocess.run(['git', 'rev-parse', '--verify', '--quiet', 'HEAD'], capture_output=True, text=True)
        first, selected, initial = scan(1, sample)
        second, _, repeated = scan(2, sample)
        if first.names != second.names or any(first[name] != second[name] for name in selected):
            raise ValueError('측정 중 경로 목록 또는 측정 대상의 내용이 바뀌었습니다')
        result = {'head': head.stdout.strip() or None, 'sample': sample, 'initial': initial, 'repeat': repeated}
        if paths:
            result['base_inputs'] = impact(second, paths, validator)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, help='측정할 Git 작업 트리 루트')
    parser.add_argument('--change', action='append', default=[], metavar='FILE', help='해당 파일을 쓰는 기본 명세와 검사 수 (반복 가능)')
    parser.add_argument('--sample', type=int, metavar='N', help='전체 경로 중 균등 간격으로 최대 N개만 지문 계산')
    args = parser.parse_args()
    try:
        print(json.dumps(measure(args.root, args.change, args.sample), ensure_ascii=False, indent=2))
    except (OSError, ValueError) as error:
        print(f'formal-bench: {error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
