# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Turn a native test command into the common verification result JSON.

usage: formal_native.py rust|node|junit -- <argv...>

rust   stable libtest summaries of `cargo test`
node   `node ... --test ...`; the adapter selects the reporters
junit  any tool that writes JUnit XML to the path given as {report} in its argv

FORMAL_RESULT and FORMAL_CHECK_ID come from the runner. The result is `failed`
only when a test itself failed. Compile, load, setup and tool errors, timeouts,
skips and missing tests are `not_run`. Exit: 0 passed, 1 failed, 2 not_run.
"""

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from xml.etree import ElementTree


EXIT = {'passed': 0, 'failed': 1, 'not_run': 2}
RUNNING = re.compile(r'running (\d+) tests?')
SUMMARY = re.compile(r'test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored; '
                     r'(\d+) measured; (\d+) filtered out(?:;.*)?')
ANSI = re.compile(r'\x1b\[[0-9;]*m')
# Node's JUnit reporter drops the failure of a test that has subtests, so read the events instead.
REPORTER = """export default async function* (source) {
  for await (const { type, data } of source) {
    if (type !== 'test:pass' && type !== 'test:fail') continue;
    yield JSON.stringify({
      pass: type === 'test:pass', name: data.name, file: data.file, nesting: data.nesting,
      suite: data.details.type === 'suite', failure: data.details.error?.failureType,
      skipped: (data.skip ?? false) !== false || (data.todo ?? false) !== false,
    }) + '\\n';
  }
  yield '{"done":true}\\n';
}
"""
# Other failure types (hooks, timeouts, cancellation) mean the test did not reach a verdict.
ASSERTIONS = {'testCodeFailure', 'uncaughtException', 'unhandledRejection', 'multipleCallbackInvocations'}


class Tally:
    def __init__(self):
        self.collected = self.executed = self.skipped = self.failed = 0
        self.problems = []


def execute(argv, env, on_line=None):
    """Run without a shell. The log stays on the adapter's own streams."""
    binary = shutil.which(argv[0])
    if not binary:
        raise ValueError(f'실행 도구 누락: {argv[0]}')
    if binary.lower().endswith(('.cmd', '.bat')):
        raise ValueError(f'배치 파일은 셸을 거치므로 실행하지 않습니다: {argv[0]}')
    sys.stdout.flush()
    if not on_line:
        return subprocess.run([binary, *argv[1:]], env=env).returncode
    with subprocess.Popen([binary, *argv[1:]], env=env, stdout=subprocess.PIPE) as proc:
        for line in proc.stdout:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            on_line(ANSI.sub('', line.decode('utf-8', 'replace')).rstrip('\r\n'))
    return proc.returncode


def rust(argv, env, folder, tally):
    pending = None

    def unfinished():
        if pending is not None:
            tally.collected += pending
            tally.problems.append('테스트 바이너리가 요약 없이 종료했습니다')

    def parse(line):
        nonlocal pending
        if match := RUNNING.fullmatch(line):
            unfinished()
            pending = int(match[1])
        elif match := SUMMARY.fullmatch(line):
            passed, failed, ignored, measured, filtered = map(int, match.groups())
            if pending != passed + failed + ignored + measured:
                tally.problems.append('libtest 요약의 테스트 수가 일치하지 않습니다')
            pending = None
            tally.collected += passed + failed + ignored + measured + filtered
            tally.executed += passed + failed + measured
            tally.skipped += ignored + filtered
            tally.failed += failed

    code = execute(argv, env, parse)
    unfinished()
    if code and not tally.failed:
        tally.problems.append(f'컴파일 또는 실행 도구 오류 (종료 코드 {code})')
    return code


def node(argv, env, folder, tally):
    if Path(argv[0]).stem.lower() != 'node':
        raise ValueError('node 모드의 첫 인자는 node 실행 파일이어야 합니다')
    if any(arg.startswith('--test-reporter') for arg in argv):
        raise ValueError('리포터는 어댑터가 지정합니다. --test-reporter 옵션을 제거하세요')
    if any(arg.startswith(('--test-name-pattern', '--test-skip-pattern', '--test-only', '--test-shard'))
           for arg in argv):
        raise ValueError('필터나 분할 실행은 누락된 테스트를 확인할 수 없습니다. 대상 파일을 지정하세요')
    reporter, report = folder / 'reporter.mjs', folder / 'events.jsonl'
    reporter.write_text(REPORTER, encoding='utf-8')
    env.pop('NODE_TEST_CONTEXT', None)  # A parent test run would replace the reporters.
    code = execute([argv[0], '--test-reporter=spec', '--test-reporter-destination=stdout',
                    f'--test-reporter={reporter.as_uri()}', f'--test-reporter-destination={report}',
                    *argv[1:]], env)
    done = False
    lines = report.read_text(encoding='utf-8').splitlines() if report.exists() else []
    for event in map(json.loads, lines):
        if event.get('done'):
            done = True
            continue
        name, file = event['name'], event.get('file')
        # A file without tests, or one that cannot load, is reported as a test named after itself.
        if (not event['nesting'] and file
                and os.path.normcase(os.path.realpath(name)) == os.path.normcase(os.path.realpath(file))):
            if not event['pass']:
                tally.problems.append(f'테스트 파일 로드 또는 실행 오류: {name}')
            continue
        broken = not event['pass'] and event.get('failure') != 'subtestsFailed'
        if event['suite'] and not event['skipped']:
            if broken:
                tally.problems.append(f'테스트 묶음 준비 또는 정리 오류: {name}')
            continue
        tally.collected += 1
        if event['skipped']:
            tally.skipped += 1
        elif not broken:
            tally.executed += 1
        elif event.get('failure') in ASSERTIONS:
            tally.executed += 1
            tally.failed += 1
        else:
            tally.problems.append(f'완료되지 않은 테스트 ({event.get("failure")}): {name}')
    if not done:
        tally.problems.append(f'Node 테스트 결과가 없거나 불완전합니다 (종료 코드 {code})')
    return code


def junit(argv, env, folder, tally):
    if not any('{report}' in arg for arg in argv):
        raise ValueError('junit 모드의 명령에는 {report} 인자가 필요합니다')
    report = folder / 'report.xml'
    code = execute([arg.replace('{report}', str(report)) for arg in argv], env)
    if not report.exists():
        raise ValueError(f'JUnit 보고서가 생성되지 않았습니다 (종료 코드 {code})')
    try:
        root = ElementTree.parse(report).getroot()
    except ElementTree.ParseError as error:
        raise ValueError(f'JUnit 보고서 해석 실패 (종료 코드 {code}): {error}') from error
    if root.tag not in ('testsuites', 'testsuite'):
        raise ValueError(f'JUnit 보고서가 아닙니다: <{root.tag}>')
    errors = 0
    for case in root.iter('testcase'):
        tally.collected += 1
        skip = case.find('skipped')
        if case.find('error') is not None:
            errors += 1
        elif case.find('failure') is not None and (skip is None or skip.get('type') != 'todo'):
            tally.executed += 1
            tally.failed += 1
        elif skip is not None:
            tally.skipped += 1
        else:
            tally.executed += 1
    # Some tools report collection or suite setup errors outside any test case.
    for suite in root.iter():
        if suite.tag not in ('testsuites', 'testsuite'):
            continue
        if (suite.find('error') is not None or suite.find('failure') is not None
                or not errors and suite.get('errors', '0') != '0'):
            errors += 1
        if 'tests' in suite.attrib and int(suite.attrib['tests']) != sum(1 for _ in suite.iter('testcase')):
            tally.problems.append('JUnit 수집 건수와 테스트 목록이 다릅니다')
        if any(int(suite.get(field, '0')) for field in ('failures', 'skipped', 'disabled')):
            tally.problems.append('JUnit 요약에 실패 또는 제외된 테스트가 있습니다')
    if errors:
        tally.problems.append(f'테스트 준비 또는 도구 오류 {errors}건 (종료 코드 {code})')
    return code


MODES = {'rust': rust, 'node': node, 'junit': junit}


def judge(tally, code):
    if tally.failed:
        return 'failed', f'테스트 {tally.failed}개 실패'
    if tally.problems:
        return 'not_run', '; '.join(tally.problems[:3])
    if code:
        return 'not_run', f'테스트 실패 없이 종료 코드 {code}'
    if not tally.collected:
        return 'not_run', '수집된 테스트가 없습니다'
    if tally.executed != tally.collected:
        return 'not_run', f'건너뛰거나 제외된 테스트 {tally.skipped}개'
    return 'passed', None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 3 or argv[0] not in MODES or argv[1] != '--':
        print(__doc__, file=sys.stderr)
        return 2
    mode, command = argv[0], argv[2:]
    target, check = os.environ.get('FORMAL_RESULT'), os.environ.get('FORMAL_CHECK_ID')
    if not target or not check:
        print('formal_native: FORMAL_RESULT와 FORMAL_CHECK_ID가 필요합니다', file=sys.stderr)
        return 2
    target = Path(target).resolve()
    tally = Tally()
    try:
        target.unlink(missing_ok=True)
        env = dict(os.environ)
        del env['FORMAL_RESULT']  # Only the adapter writes the result.
        with tempfile.TemporaryDirectory(prefix='formal-native-') as folder:
            code = MODES[mode](command, env, Path(folder).resolve(), tally)
        status, why = judge(tally, code)
    except (OSError, ValueError) as error:
        # Keep an assertion failure already seen; anything else is not a verdict.
        status, why = ('failed' if tally.failed else 'not_run'), str(error)
    result = {'check': check, 'status': status, 'collected': tally.collected,
              'executed': tally.executed, 'skipped': tally.skipped}
    if why:
        result['reason'] = why
        print(f'formal_native: {check} {status}: {why}', file=sys.stderr)
    if status == 'failed':
        result['replay'] = subprocess.list2cmdline(command) if os.name == 'nt' else shlex.join(command)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(result, ensure_ascii=False) + '\n', encoding='utf-8')
    except OSError as error:
        print(f'formal_native: 결과 저장 실패: {error}', file=sys.stderr)
        return 2
    return EXIT[status]


if __name__ == '__main__':
    # Diagnostics are Korean; a redirected Windows stream would otherwise use the ANSI code page.
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.exit(main())
