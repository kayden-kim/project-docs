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
from formal_guard import add_completion_options, parse_evidence, preflight


def main():
    parser = add_completion_options(argparse.ArgumentParser(description=__doc__, allow_abbrev=False))
    parser.add_argument('--evidence-env', action='store_true',
                        help='레시피 전용: 옵션을 FORMAL_EVIDENCE 환경 변수에서 읽으며 다른 옵션과 함께 쓰지 않음')
    args = parser.parse_args()
    if args.evidence_env:
        if any(value is not None for name, value in vars(args).items() if name != 'evidence_env'):
            parser.error('--evidence-env는 다른 옵션과 함께 쓸 수 없습니다')
        try:
            args = parse_evidence(os.environ.get('FORMAL_EVIDENCE', ''))
        except ValueError as error:
            print(f'formal-verify: formal_evidence: {error}', file=sys.stderr)
            return 2
    args.jobs = args.jobs or 1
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
    status = formal.run_required(args, preflight=preflight)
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
    for target, option, name, variable in (
        (args.scenario_target, '--scenario-results', 'scenarios.json', 'FORMAL_SCENARIO_RUN'),
        (args.mutation_target, '--mutations', 'mutations.json', 'FORMAL_MUTATION_RUN'),
    ):
        if not target:
            continue
        path = folder / name
        print(f'{target} 시작: {path}', flush=True)
        status = subprocess.run(['just', target, path.as_posix()], env={**os.environ, variable: attempt}).returncode
        if status or not path.is_file():
            print(f'{target} 실패 (종료 코드 {status}): 이번 실행 결과 확인 불가: {path}', file=sys.stderr)
            return status or 2
        print(f'{target} 통과', flush=True)
        producers[path.stem] = target
        options.extend([option, str(path)])

    collecting = perf_counter_ns()
    producer_hashes = {}
    status = formal_coverage.main(options, attempt=attempt, producer_hashes=producer_hashes)
    if status:
        return status
    finished = perf_counter_ns()
    # Only the axes accepted by --complete belong to this run. Old receipts can still exist on disk.
    summary, summary_hash = formal.read_inventory(formal_coverage.DEFAULT_OUTPUT)
    axes = {'formal': summary, 'properties': summary['properties']}
    reports = {scope: formal.file_hash(formal.OUTPUT / f'{scope}.json')
               for scope, axis in axes.items() if axis['results']}
    record = {'attempt': attempt, 'at': at, 'reports': reports, 'summary_hash': summary_hash,
              'jobs': args.jobs, 'producers': producers, 'producer_hashes': producer_hashes,
              'verify_ms': formal.milliseconds(finished - start),
              'coverage_ms': formal.milliseconds(finished - collecting)}
    receipt.write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    print(f"formal-verify: {record['verify_ms']} ms (집계 {record['coverage_ms']} ms 포함) → {receipt}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
