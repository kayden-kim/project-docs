"""Run adopted checks, project evidence producers and the final coverage decision in order."""

import argparse
import subprocess
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
import formal
import formal_coverage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guard', help='이전 채택본의 보호 기준 보고서')
    parser.add_argument('--scenario-target', help='일반 시험을 실행해 지정한 경로에 결과를 쓰는 just 타깃')
    parser.add_argument('--mutation-target', help='결함을 주입해 지정한 경로에 결과를 쓰는 just 타깃')
    args = parser.parse_args()
    status = formal.main(['--scope', 'required'])
    if status:
        return status

    options = ['--complete']
    if args.guard:
        options.extend(['--guard', args.guard])
    # Never accept an earlier producer's file, even if the revision and normal run ID are unchanged.
    folder = formal.OUTPUT / f'evidence-{uuid4().hex}'
    try:
        if args.scenario_target or args.mutation_target:
            folder.mkdir()
        for target, option, name in ((args.scenario_target, '--scenario-results', 'scenarios.json'),
                                     (args.mutation_target, '--mutations', 'mutations.json')):
            if not target:
                continue
            path = folder / name
            print(f'{target} 시작: {path}', flush=True)
            status = subprocess.run(['just', target, path.as_posix()]).returncode
            if status or not path.is_file():
                print(f'{target} 실패 (종료 코드 {status}): 이번 실행 결과 확인 불가: {path}', file=sys.stderr)
                return status or 2
            print(f'{target} 통과', flush=True)
            options.extend([option, str(path)])
    except OSError as error:
        print(f'formal-verify: {error}', file=sys.stderr)
        return 2
    return formal_coverage.main(options)


if __name__ == '__main__':
    sys.exit(main())
