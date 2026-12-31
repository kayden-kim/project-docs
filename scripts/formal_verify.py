"""Run adopted checks, project evidence producers and the final coverage decision in order."""

import argparse
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
from time import perf_counter_ns
from uuid import uuid4

sys.dont_write_bytecode = True
import formal
import formal_coverage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guard', help='이전 채택본의 보호 기준 보고서')
    parser.add_argument('--scenario-target', help='일반 시험을 실행해 지정한 경로에 결과를 쓰는 just 타깃')
    parser.add_argument('--mutation-target', help='결함을 주입해 지정한 경로에 결과를 쓰는 just 타깃')
    parser.add_argument('--jobs', type=int, choices=range(1, 33), default=1, metavar='N',
                        help='독립 검사 동시 실행 상한 (1~32, 기본 1)')
    args = parser.parse_args()
    receipt = formal.OUTPUT / 'completion.json'
    try:
        receipt.unlink(missing_ok=True)
        return _verify(args, receipt)
    except (OSError, ValueError) as error:
        print(f'formal-verify: {error}', file=sys.stderr)
        return 2


def _verify(args, receipt):
    at = datetime.now(timezone.utc).isoformat()
    start = perf_counter_ns()
    status = formal.main(['--scope', 'required', '--jobs', str(args.jobs)])
    if status:
        return status

    options = ['--complete']
    if args.guard:
        options.extend(['--guard', args.guard])
    # Never accept an earlier producer's file, even if the revision and normal run ID are unchanged.
    attempt = uuid4().hex
    folder = formal.OUTPUT / f'evidence-{attempt}'
    producers = {}
    if args.scenario_target or args.mutation_target:
        folder.mkdir()
    for target, option, name in ((args.scenario_target, '--scenario-results', 'scenarios.json'),
                                 (args.mutation_target, '--mutations', 'mutations.json')):
        if not target:
            continue
        path = folder / name
        print(f'{target} 시작: {path}', flush=True)
        env = dict(os.environ, FORMAL_SCENARIO_RUN=attempt) if option == '--scenario-results' else None
        status = subprocess.run(['just', target, path.as_posix()], env=env).returncode
        if status or not path.is_file():
            print(f'{target} 실패 (종료 코드 {status}): 이번 실행 결과 확인 불가: {path}', file=sys.stderr)
            return status or 2
        print(f'{target} 통과', flush=True)
        producers[path.stem] = target
        options.extend([option, str(path)])

    collecting = perf_counter_ns()
    status = formal_coverage.main(options, scenario_run=attempt)
    if status:
        return status
    finished = perf_counter_ns()
    # Only the axes accepted by --complete belong to this run. Old receipts can still exist on disk.
    summary, summary_hash = formal.read_inventory(formal_coverage.DEFAULT_OUTPUT)
    axes = {'formal': summary, 'properties': summary['properties']}
    reports = {scope: formal.file_hash(formal.OUTPUT / f'{scope}.json')
               for scope, axis in axes.items() if axis['results']}
    record = {'attempt': attempt, 'at': at, 'reports': reports, 'summary_hash': summary_hash,
              'jobs': args.jobs, 'producers': producers, 'verify_ms': formal.milliseconds(finished - start),
              'coverage_ms': formal.milliseconds(finished - collecting)}
    receipt.write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    print(f"formal-verify: {record['verify_ms']} ms (집계 {record['coverage_ms']} ms 포함) → {receipt}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
