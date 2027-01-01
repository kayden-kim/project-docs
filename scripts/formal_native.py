# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Turn a native test command into the common verification result JSON.

usage: formal_native.py rust|node|junit|go -- <argv...>

rust   stable libtest summaries of `cargo test`
node   `node ... --test ...`; the adapter selects the reporters
junit  any tool that writes JUnit XML to the path given as {report} in its argv
go     `go test ...`; the adapter adds `-json -count=1` and selects every test

FORMAL_RESULT and FORMAL_CHECK_ID come from the runner. The result is `failed`
only when an assertion about the product failed. Other exceptions, compile, load,
setup and tool errors, timeouts, skips and missing tests are `not_run`; a failure
already proven is kept when they occur together. Exit: 0 passed, 1 failed, 2 not_run.

What proves an assertion depends on the tool:
rust   the panic message of an assert macro or a proptest failure carrying one,
       or `should_panic` without a panic. A replay string alone proves nothing.
       libtest cannot tell other panics apart, including custom assert! messages.
node   a thrown AssertionError, directly or as the cause of a fast-check failure
junit  <failure>, as opposed to <error>
go     `t.Attr("formal.violation", <minimal input>)` on the failing test (Go 1.25+)

Measurements. Each worker of a test may write one JSON file into FORMAL_PARTS:
{"workload", "replay", "not_run", "files", "test_id"}. A part with test_id holds
that one test's batch and is counted for the collected test of the same ID.

Durations. With FORMAL_FIXED_TIMING=1 and FORMAL_COLLECT_IDS=1 a pass may add
`test_ns`, each test ID to the time its tool reported, in integer ns. It is
omitted unless every ID has one: node `duration_ms`, junit `time`, go `Elapsed`
(10 ms steps); stable libtest reports none. IDs that repeat or do not match the
collected count are then omitted too, as a fixed check need not register them.

Input trace. FORMAL_READS is always left partial, which forbids result reuse, unless
FORMAL_NATIVE_INPUTS names the running mode and one writer of the project's own
command wrote {"files": [<every build and runtime input>], "complete": true} there
during this run. junit also needs "build": [<class files compiled by this run>].
The trace stays partial when it omits anything the adapter saw, when the build
evidence below is missing, or when the result is not a clean passed or failed.

rust   dep-info of the test binaries of a direct `cargo test`; Cargo.lock
node   the module load record (Node 22.15+); package.json and lock files
go     `go list -deps -test` of the tested packages; go.mod, go.sum, go.work
junit  per test class a .class file and a declared JVM source; Maven or Gradle files
"""

from contextlib import suppress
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
OPT_IN = 'FORMAL_NATIVE_INPUTS'
CARGO_CONFIG = ('Cargo.lock', 'rust-toolchain', 'rust-toolchain.toml', '.cargo/config', '.cargo/config.toml')
NODE_LOCKS = ('package-lock.json', 'npm-shrinkwrap.json', 'pnpm-lock.yaml', 'yarn.lock')
JVM_BUILDS = ('pom.xml', 'build.gradle', 'build.gradle.kts')
JVM_CONFIG = (*JVM_BUILDS, 'settings.gradle', 'settings.gradle.kts', 'gradle.properties', 'gradle.lockfile',
              'gradle/libs.versions.toml')
JVM_SOURCES = ('.java', '.kt', '.scala', '.groovy')
GO_FILES = ('GoFiles', 'CgoFiles', 'CFiles', 'CXXFiles', 'MFiles', 'HFiles', 'FFiles', 'SFiles', 'SwigFiles',
            'SwigCXXFiles', 'SysoFiles', 'EmbedFiles', 'TestGoFiles', 'TestEmbedFiles', 'XTestGoFiles',
            'XTestEmbedFiles')
RUNNING = re.compile(r'running (\d+) tests?')
CASE = re.compile(r'test (.+) \.\.\. (?:ok|FAILED|ignored(?:, .*)?)')
SUMMARY = re.compile(r'test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored; '
                     r'(\d+) measured; (\d+) filtered out(?:;.*)?')
# libtest prints the captured output of each failed test under its own header.
SECTION = re.compile(r'---- (.+) stdout ----')
PANIC = re.compile(r"thread '.*' (?:\(\d+\) )?panicked at .+:\d+:\d+:")
ASSERTION = re.compile(r'(?:Test failed: )?assertion (?:failed\b|`[^`]*` failed)')
NO_PANIC = 'note: test did not panic as expected'
ANSI = re.compile(r'\x1b\[[0-9;]*m')
# Node's JUnit reporter drops the failure of a test that has subtests, so read the events instead.
REPORTER = """// fast-check wraps what the property threw. A property returning false has no other form.
function asserted(error) {
  if (String(error?.message).startsWith('Property failed after ')) {
    error = error.cause;
    if (error?.message === 'Property failed by returning false') return true;
  }
  return error?.name === 'AssertionError' || error?.code === 'ERR_ASSERTION';
}
export default async function* (source) {
  for await (const { type, data } of source) {
    if (type !== 'test:pass' && type !== 'test:fail') continue;
    yield JSON.stringify({
      pass: type === 'test:pass', name: data.name, file: data.file, nesting: data.nesting,
      suite: data.details.type === 'suite', failure: data.details.error?.failureType,
      duration: data.details.duration_ms,
      asserted: asserted(data.details.error?.cause),
      skipped: [data.skip, data.todo, data.expectFailure].some(mark => (mark ?? false) !== false),
    }) + '\\n';
  }
  yield JSON.stringify({done: true, version: process.version}) + '\\n';
}
"""
# This hook sees module loads, not arbitrary file reads. Each worker owns its output.
NODE_INPUTS = r"""const {registerHooks} = require('node:module');
const {writeFileSync} = require('node:fs');
const {fileURLToPath} = require('node:url');
const {threadId} = require('node:worker_threads');
const {join} = require('node:path');
if (registerHooks) {
  const files = new Set();
  registerHooks({load(url, context, next) {
    const loaded = next(url, context);
    if (url.startsWith('file:')) files.add(fileURLToPath(url));
    return loaded;
  }});
  process.on('exit', () => {
    writeFileSync(join(__dirname, `modules-${process.pid}-${threadId}.json`), JSON.stringify([...files]));
  });
}
"""
# Failures of a test body. Hooks, timeouts and cancellation mean the test did not reach a verdict.
BODY_FAILURES = {'testCodeFailure', 'uncaughtException', 'unhandledRejection'}


class Tally:
    def __init__(self):
        self.collected = self.executed = self.skipped = self.failed = 0
        self.unproven = 0  # Failed tests without evidence that an assertion failed.
        self.problems = []
        self.ids = [] if os.environ.get('FORMAL_COLLECT_IDS') == '1' else None
        # ID -> reported ns, or None when unusable. Collected only for a fixed check's durations.
        self.times = {} if self.ids is not None and os.environ.get('FORMAL_FIXED_TIMING') == '1' else None
        self.inputs = set()
        self.replay = []
        self.observations = {}
        # Completeness evidence: build configuration a trace must also name, and why it cannot be trusted.
        self.locks, self.gaps = set(), []
        self.classes, self.started = [], 0

    def time(self, test, value, unit):
        if self.times is None:
            return
        try:
            ns = float(value) * unit
        except (TypeError, ValueError):
            ns = -1
        self.times[test] = round(ns) if 0 <= ns < float('inf') else None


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
            if on_line(ANSI.sub('', line.decode('utf-8', 'replace')).rstrip('\r\n')):
                continue  # Cargo metadata may contain build environment values.
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
    return proc.returncode


def ancestor_files(source, names):
    """Existing build configuration from the source's folder up to the work tree root."""
    root, folder = Path.cwd().resolve(), Path(source).resolve().parent
    while folder.is_relative_to(root):
        yield from (folder / name for name in names if (folder / name).is_file())
        if folder == root:
            break
        folder = folder.parent


def cargo_inputs(event, tally):
    """Observe local crates and the dep-info of what Cargo built. Return whether dep-info was read."""
    root = Path.cwd().resolve()
    manifest = Path(event['manifest_path']).resolve()
    if not manifest.is_relative_to(root):
        # Registry and git crates are pinned by Cargo.lock; a path dependency is not.
        if 'path+' in event.get('package_id', ''):
            tally.gaps.append(f'작업 트리 밖의 경로 의존성: {manifest}')
        return False
    tally.inputs.update((manifest, Path(event['target']['src_path'])))
    tally.locks.update(ancestor_files(manifest, CARGO_CONFIG))
    for name in event['filenames']:
        artifact = Path(name).resolve()
        if not artifact.is_relative_to(root):
            continue
        stem = artifact.stem
        if artifact.suffix in ('.rlib', '.rmeta'):
            stem = stem.removeprefix('lib')
        dep = artifact.with_name(stem + '.d')
        if not dep.is_file():
            continue
        # rustc emits one empty make rule per input, including include! files.
        for line in dep.read_text(encoding='utf-8').splitlines():
            if line.endswith(':') and not line.startswith('#'):
                path = Path(line[:-1].replace(r'\ ', ' '))
                if path.is_file() and 'target' not in path.parts:
                    tally.inputs.add(path)
        return True
    tally.gaps.append(f'로컬 빌드 대상의 dep-info를 확인하지 못했습니다: {manifest}')
    return False


def rust(argv, env, folder, tally):
    pending = section = None
    failures = panicked = compiled = built = False
    fresh = rebuilt = 0
    asserted = set()  # Failed tests of the current binary that violated an assertion.
    cargo = ('FORMAL_READS' in env and Path(argv[0]).stem.lower() == 'cargo' and argv[1:2] == ['test']
             and not any(arg.startswith('--message-format') for arg in argv))
    if cargo:
        argv = [*argv[:2], '--message-format=json-render-diagnostics', *argv[2:]]

    def unfinished():
        if pending is not None:
            tally.collected += pending
            tally.problems.append('테스트 바이너리가 요약 없이 종료했습니다')

    def parse(line):
        nonlocal pending, cargo, section, failures, panicked, compiled, built, fresh, rebuilt
        if cargo and line.startswith('{'):
            try:
                event = json.loads(line)
            except ValueError:
                return  # Arbitrary build script output is not a Cargo message.
            if isinstance(event, dict):
                if event.get('reason') == 'compiler-artifact':
                    if event.get('fresh') is True:
                        fresh += 1
                    elif event.get('fresh') is False:
                        rebuilt += 1
                    if cargo_inputs(event, tally) and event.get('profile', {}).get('test'):
                        compiled = True
                elif event.get('reason') == 'build-finished':
                    cargo, built = False, event.get('success') is True
                return 'reason' in event
        elif line in ('failures:', 'successes:'):  # --show-output also prints sections for passes.
            failures, section = line == 'failures:', None
        elif failures and (header := SECTION.fullmatch(line)):
            section = header[1]
        elif section and (panicked and ASSERTION.match(line) or line.startswith(NO_PANIC)):
            asserted.add(section)
        elif match := RUNNING.fullmatch(line):
            unfinished()
            pending = int(match[1])
            failures, section = False, None
            asserted.clear()
        elif tally.ids is not None and pending is not None and (case := CASE.fullmatch(line)):
            tally.ids.append(case[1])
        elif match := SUMMARY.fullmatch(line):
            passed, failed, ignored, measured, filtered = map(int, match.groups())
            if pending != passed + failed + ignored + measured:
                tally.problems.append('libtest 요약의 테스트 수가 일치하지 않습니다')
            pending = section = None
            failures = False
            proven = min(len(asserted), failed)
            tally.collected += passed + failed + ignored + measured + filtered
            tally.executed += passed + proven + measured
            tally.skipped += ignored + filtered
            tally.failed += proven
            tally.unproven += failed - proven
        panicked = bool(PANIC.fullmatch(line))

    code = execute(argv, env, parse)
    unfinished()
    if built and fresh + rebuilt:
        tally.observations = {'cargo_fresh': fresh, 'cargo_rebuilt': rebuilt}
    if code and not (tally.failed or tally.unproven):
        tally.problems.append(f'컴파일 또는 실행 도구 오류 (종료 코드 {code})')
    if not (compiled and built):
        tally.gaps.append('직접 실행한 cargo test의 빌드 완료와 테스트 바이너리 dep-info를 확인하지 못했습니다')
    elif not any(path.name == 'Cargo.lock' for path in tally.locks):
        tally.gaps.append('작업 트리에 Cargo.lock이 없습니다')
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
    preload = []
    if 'FORMAL_READS' in env:
        hook = folder / 'inputs.cjs'
        hook.write_text(NODE_INPUTS, encoding='utf-8')
        preload = ['--require', str(hook)]
    code = execute([argv[0], *preload, '--test-reporter=spec', '--test-reporter-destination=stdout',
                    f'--test-reporter={reporter.as_uri()}', f'--test-reporter-destination={report}',
                    *argv[1:]], env)
    loaded, tests = set(), set()
    for path in folder.glob('modules-*.json'):
        loaded.update(map(Path, json.loads(path.read_bytes())))
    tally.inputs.update(loaded)
    done = False
    lines = report.read_text(encoding='utf-8').splitlines() if report.exists() else []
    for event in map(json.loads, lines):
        if event.get('done'):
            done = True
            tally.observations = {'node_version': event['version']}
            continue
        name, file = event['name'], event.get('file')
        if file:
            tests.add(Path(file))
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
        if tally.ids is not None and file:
            tally.ids.append(test := f'{Path(os.path.relpath(file)).as_posix()}::{name}')
            tally.time(test, event.get('duration'), 1e6)
        if event['skipped']:
            tally.skipped += 1
        elif not broken:
            tally.executed += 1
        elif event['asserted'] and event.get('failure') in BODY_FAILURES:
            tally.executed += 1
            tally.failed += 1
        else:
            tally.problems.append(f'단언 위반이 아닌 실패 또는 미완료 ({event.get("failure")}): {name}')
    if not done:
        tally.problems.append(f'Node 테스트 결과가 없거나 불완전합니다 (종료 코드 {code})')
    tally.inputs.update(tests)
    seen = {os.path.normcase(os.path.realpath(path)) for path in loaded}
    if not tests or any(os.path.normcase(os.path.realpath(path)) not in seen for path in tests):
        tally.gaps.append('실행한 테스트 파일의 Node 모듈 로드 기록이 없습니다 (Node 22.15+ 필요)')
    locks = {path for test in tests for path in ancestor_files(test, ('package.json', *NODE_LOCKS))}
    tally.locks.update(locks)
    if any('node_modules' in path.parts for path in loaded) and not any(path.name in NODE_LOCKS for path in locks):
        tally.gaps.append('외부 패키지를 불러왔지만 작업 트리에 잠금 파일이 없습니다')
    return code


def junit(argv, env, folder, tally):
    if not any('{report}' in arg for arg in argv):
        raise ValueError('junit 모드의 명령에는 {report} 인자가 필요합니다')
    report, marker = folder / 'report.xml', folder / 'started'
    marker.touch()
    tally.started = marker.stat().st_mtime_ns  # Older class files are not from this run.
    code = execute([arg.replace('{report}', str(report)) for arg in argv], env)
    if not report.exists():
        raise ValueError(f'JUnit 보고서가 생성되지 않았습니다 (종료 코드 {code})')
    try:
        root = ElementTree.parse(report).getroot()
    except ElementTree.ParseError as error:
        raise ValueError(f'JUnit 보고서 해석 실패 (종료 코드 {code}): {error}') from error
    if root.tag not in ('testsuites', 'testsuite'):
        raise ValueError(f'JUnit 보고서가 아닙니다: <{root.tag}>')
    # A suite may be produced by another runner or by several JVMs. Never export the property bag.
    versions = {prop.get('value', '') for prop in root.iterfind(".//properties/property[@name='java.version']")}
    if len(versions) == 1 and re.fullmatch(r'[0-9][a-zA-Z0-9._+-]{0,79}', version := versions.pop()):
        tally.observations = {'java_version': version}
    errors = 0
    for case in root.iter('testcase'):
        tally.collected += 1
        tally.classes.append(case.get('classname'))
        if tally.ids is not None and case.get('name'):
            tally.ids.append(test := '.'.join(filter(None, (case.get('classname'), case.get('name')))))
            tally.time(test, case.get('time'), 1e9)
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


# go test reports nothing about the tests a filter removes, and repeated or listed runs are not one verdict.
GO_REJECTED = {'run', 'skip', 'list', 'count', 'fuzz', 'args'}


def go(argv, env, folder, tally):
    if Path(argv[0]).stem.lower() != 'go' or argv[1:2] != ['test']:
        raise ValueError('go 모드의 명령은 go test로 시작해야 합니다')
    flags = {arg.lstrip('-').removeprefix('test.').split('=', 1)[0] for arg in argv[2:] if arg.startswith('-')}
    if flags & GO_REJECTED:
        raise ValueError(f'go 모드에서 쓸 수 없는 옵션: {", ".join(sorted(flags & GO_REJECTED))}')
    cached = ran = 0
    tests, violations, packages = {}, {}, {}  # Tests are keyed by (package, name).
    elapsed = {}

    def parse(line):
        nonlocal cached, ran
        try:
            event = json.loads(line)
            action = event['Action']
        except (ValueError, TypeError, KeyError):
            return
        if 'Output' in event:
            sys.stdout.buffer.write(event['Output'].encode('utf-8'))
        if name := event.get('Test'):
            key = event['Package'], name
            if action == 'run':
                tests[key] = None
            elif action in ('pass', 'fail', 'skip'):
                tests[key] = action
                # A test repeated by -cpu has no single duration.
                elapsed[key] = None if key in elapsed else event.get('Elapsed')
            elif action == 'attr' and event.get('Key') == 'formal.violation':
                violations[key] = event.get('Value', '')
        elif action == 'fail':
            packages[event['Package']] = 'FailedBuild' in event
        elif action == 'output' and event.get('Package'):
            # Only go test's package summary, never test output. This is NOT the build cache.
            prefix = f"ok  \t{event['Package']}\t"
            output = event.get('Output', '')
            if output.startswith(prefix):
                duration = output[len(prefix):].split('\t', 1)[0].strip()
                if duration == '(cached)':
                    cached += 1
                elif re.fullmatch(r'[0-9.]+s', duration):
                    ran += 1
        return True

    # The empty filters override any -run or -skip that GOFLAGS carries.
    code = execute([argv[0], 'test', '-json', '-count=1', '-run=', '-skip=', *argv[2:]], env, parse)
    sys.stdout.buffer.flush()
    if cached + ran:
        tally.observations = {'go_test_cached': cached, 'go_test_ran': ran}
    if env.get(OPT_IN) == 'go':
        go_sources(argv, env, {package for package, _ in tests} | packages.keys(), tally)
    for key, outcome in tests.items():
        package, name = key
        label = f'{package}::{name}'
        tally.collected += 1
        if tally.ids is not None:
            tally.ids.append(label)
            tally.time(label, elapsed.get(key), 1e9)
        if violations.get(key, '').strip() and outcome == 'fail':
            tally.executed += 1
            tally.failed += 1
            tally.replay.append(f'{label}: {violations[key]}')
        elif key in violations:
            tally.problems.append(f'위반 근거와 실패 판정이 일치하지 않는 테스트: {label}')
        elif outcome == 'pass':
            tally.executed += 1
        elif outcome == 'skip':
            tally.skipped += 1
        elif outcome is None:
            tally.problems.append(f'끝나지 않은 테스트: {label}')
        elif any(other == package and child.startswith(f'{name}/') and result == 'fail'
                 for (other, child), result in tests.items()):
            tally.executed += 1  # The failed subtest carries the verdict.
        else:
            tally.unproven += 1
    # A package can fail outside its tests: build, vet, init, TestMain or a crash between tests.
    broken = {package for (package, _), outcome in tests.items() if outcome in ('fail', None)}
    for package, build in packages.items():
        if package not in broken:
            tally.problems.append(f'{"빌드 실패" if build else "테스트 밖의 패키지 실패"}: {package}')
    return code


def go_sources(argv, env, packages, tally):
    """Ask the toolchain which files it compiles for the tested packages under the same build flags."""
    flags, args = [], iter(argv[2:])
    for arg in args:
        name, joined, value = arg.lstrip('-').partition('=')
        if not arg.startswith('-'):
            continue
        if name in ('C', 'overlay'):
            tally.gaps.append(f'-{name} 옵션의 빌드 입력은 확인할 수 없습니다')
            return
        if name in ('tags', 'mod', 'modfile'):
            if not joined:
                value = next(args, '')
            flags.append(f'-{name}={value}')
            if name == 'modfile':
                tally.locks.add(Path(value))
        elif name in ('race', 'msan', 'asan', 'trimpath'):
            flags.append(arg)
    if '-overlay' in env.get('GOFLAGS', ''):
        tally.gaps.append('GOFLAGS의 -overlay 빌드 입력은 확인할 수 없습니다')
        return
    if not packages:
        tally.gaps.append('테스트를 실행한 Go 패키지가 없습니다')
        return
    proc = subprocess.run([shutil.which(argv[0]), 'list', '-deps', '-test', '-json', *flags, *sorted(packages)],
                          env=env, stdout=subprocess.PIPE)
    if proc.returncode:
        tally.gaps.append(f'go list로 빌드 입력을 확인하지 못했습니다 (종료 코드 {proc.returncode})')
        return
    root, output, decoder, end = Path.cwd().resolve(), proc.stdout.decode('utf-8'), json.JSONDecoder(), 0
    modules, external = set(), False
    while (start := output.find('{', end)) >= 0:
        package, end = decoder.raw_decode(output, start)
        if package.get('Standard') or package['ImportPath'].endswith('.test'):  # Toolchain, generated main.
            continue
        if 'Error' in package or 'DepsErrors' in package or 'Dir' not in package:
            tally.gaps.append(f'go list 패키지 오류: {package["ImportPath"]}')
            continue
        module = package.get('Module', {})
        source, directory = module.get('Replace', module), Path(package['Dir']).resolve()
        if source.get('Version') and not directory.is_relative_to(root):
            external = True  # Module cache, pinned by go.sum.
            continue
        tally.inputs.update(directory / name for field in GO_FILES for name in package.get(field, ()))
        if 'GoMod' in source and not source.get('Version'):
            modules.add(Path(source['GoMod']))
    sums = {path.with_suffix('.sum') for path in modules if path.with_suffix('.sum').is_file()}
    tally.locks.update(modules, sums)
    for path in modules:
        tally.locks.update(ancestor_files(path, ('go.work', 'go.work.sum')))
    if not modules:
        tally.gaps.append('작업 트리의 go.mod를 확인하지 못했습니다')
    elif external and not sums:
        tally.gaps.append('외부 모듈을 사용하지만 go.sum이 없습니다')


MODES = {'rust': rust, 'node': node, 'junit': junit, 'go': go}


def attributed(part, tally, source):
    """File a part that names its test under that collected ID; it holds one test's batch."""
    from formal_contract import text

    test, stats = text(part['test_id'], source), part.get('workload')
    if not isinstance(stats, dict) or {'test_cases', 'test_class_hits'} & stats.keys():
        raise ValueError(f'{source}: test_id에는 그 시험 하나의 workload가 필요합니다')
    if tally.ids is None:
        return stats  # The check registers no test_ids, so nothing is counted per test.
    if test not in tally.ids:
        raise ValueError(f'{source}: 수집한 시험이 아닌 test_id: {test}')
    classes = stats.get('class_hits', {})
    return dict(stats, class_hits=classes, test_cases={test: stats.get('cases')}, test_class_hits={test: classes})


def collect_parts(folder, tally):
    """Merge disjoint generated batches, never test method counts or configured case budgets."""
    from formal_contract import add_generated_workload, fields, read, text

    # Windows can hand us a short name or a junction for the working directory.
    root = Path.cwd().resolve()
    total = {}
    for path in sorted(folder.iterdir()):
        if path.suffix != '.json' or path.is_symlink() or not path.is_file():
            raise ValueError(f'잘못된 계측 파일: {path.name}')
        part = read(path)
        fields(part, set(), {'files', 'workload', 'replay', 'not_run', 'test_id'}, path.name)
        if not part or not isinstance(part.get('files', []), list):
            raise ValueError(f'{path.name}: 계측 항목과 올바른 files 배열이 필요합니다')
        for raw in part.get('files', []):
            source = Path(text(raw, path.name)).resolve(strict=True)
            if not source.is_relative_to(root) or source.is_relative_to(root / '.work') or not source.is_file():
                raise ValueError(f'{path.name}: 작업 트리 입력이 아닙니다: {raw}')
            tally.inputs.add(source)
        if 'not_run' in part:
            tally.problems.append(text(part['not_run'], path.name))
        if 'replay' in part:
            tally.replay.append(text(part['replay'], path.name))
        if 'test_id' in part:
            stats = attributed(part, tally, path.name)
        elif 'workload' in part:
            stats = part['workload']
        else:
            continue
        add_generated_workload(total, stats, path.name)
        if not stats['cases']:
            tally.problems.append(f'{path.name}: 실제 판정 0건')
    return total


def work_tree_inputs(paths, folder):
    """Split paths into fingerprintable work tree files and those outside the tree."""
    root, files, outside = Path.cwd().resolve(), set(), set()
    for path in paths:
        path = path.resolve()
        if path.is_relative_to(folder):
            continue
        if not path.is_relative_to(root):
            outside.add(str(path))
            continue
        relative = path.relative_to(root)
        if relative.parts[0] != '.work' and 'node_modules' not in relative.parts:
            files.add(relative.as_posix())
    return files, outside


def jvm_gaps(build, files, tally):
    """Each JUnit test class needs a class file compiled in this run and a declared source of the same name."""
    gaps, outputs = [], []
    for raw in build:
        path = Path(raw).resolve()
        if path.suffix == '.class' and path.is_file() and path.stat().st_mtime_ns >= tally.started:
            with path.open('rb') as stream:
                if stream.read(4) == b'\xca\xfe\xba\xbe':
                    outputs.append(f'/{path.with_suffix("").as_posix()}')
                    continue
        gaps.append(f'이번 실행에서 만든 class 파일이 아닙니다: {raw}')
    sources = {f'/{os.path.splitext(name)[0]}': name for name in files if name.endswith(JVM_SOURCES)}
    for name in set(tally.classes):
        suffix = f'/{name.split("$")[0].replace(".", "/")}' if name else None
        matched = [path for stem, path in sources.items() if suffix and stem.endswith(suffix)]
        if not matched or not any(output.endswith(f'/{name.replace(".", "/")}') for output in outputs):
            gaps.append(f'테스트 클래스의 빌드 결과나 선언한 소스가 없습니다: {name}')
        for path in matched:
            tally.locks.update(ancestor_files(path, JVM_CONFIG))
    if not tally.classes or not any(path.name in JVM_BUILDS for path in tally.locks):
        gaps.append('테스트 클래스의 Maven 또는 Gradle 빌드 파일을 확인하지 못했습니다')
    return gaps


def complete_inputs(mode, opted, declared, observed, outside, folder, tally):
    """Return the whole input set of an opted-in trace, or the reasons it cannot be called complete."""
    if opted != mode:
        return None, [f'{OPT_IN}={opted}는 {mode} 실행과 다릅니다']
    if declared is None:
        return None, ['이번 실행에서 FORMAL_READS가 작성되지 않았습니다']
    if not declared['complete']:
        return None, ['FORMAL_READS.complete가 true가 아닙니다']
    root, files, gaps = Path.cwd().resolve(), set(), list(tally.gaps)
    for raw in declared['files']:
        path = Path(raw).resolve()
        if path.is_relative_to(root) and path.is_file():
            files.add(path.relative_to(root).as_posix())
        else:
            gaps.append(f'작업 트리의 파일이 아닌 선언: {raw}')
    if mode == 'junit':
        gaps += jvm_gaps(declared.get('build', []), files, tally)
    locks, external = work_tree_inputs(tally.locks, folder)
    if outside | external:
        gaps.append(f'작업 트리 밖의 입력: {", ".join(sorted(outside | external)[:3])}')
    if missing := (observed | locks) - files:
        gaps.append(f'추적에 빠진 관찰 입력·빌드 설정: {", ".join(sorted(missing)[:5])}')
    return (None, gaps) if gaps else (sorted(files), [])


def read_declared(target, mode):
    """Read the trace the project's command wrote during this run."""
    if not target.exists():
        return None
    from formal_contract import read, fields, text

    declared = read(target)
    fields(declared, {'files', 'complete'}, {'build'} if mode == 'junit' else set(), target)
    for name in ('files', 'build'):
        values = declared.get(name, [])
        if not isinstance(values, list):
            raise ValueError(f'FORMAL_READS.{name}: 경로 배열이 필요합니다')
        for value in values:
            text(value, target)
    if not isinstance(declared['complete'], bool):
        raise ValueError('FORMAL_READS.complete: true 또는 false가 필요합니다')
    return declared


def collect_evidence(mode, folder, env, tally):
    """Leave a partial trace. Return the files that may be marked complete after a clean verdict."""
    trace = env.get('FORMAL_READS')
    workload = env.get('FORMAL_WORKLOAD')
    parts = folder / 'parts'
    stats = collect_parts(parts, tally) if any(parts.iterdir()) else None
    if stats:
        if not workload or Path(workload).exists():
            raise ValueError('생성량은 FORMAL_PARTS 또는 FORMAL_WORKLOAD 중 한 곳에만 기록하세요')
        Path(workload).write_text(json.dumps(stats), encoding='utf-8')
    if not trace:
        return None
    target = Path(trace)
    declared = read_declared(target, mode)
    observed, outside = work_tree_inputs(tally.inputs, folder)
    files = observed.union(declared['files'] if declared else ())
    write_trace(target, sorted(files), False)
    if not (opted := env.get(OPT_IN)):
        return None
    complete, gaps = complete_inputs(mode, opted, declared, observed, outside, folder, tally)
    if gaps:
        print(f'formal_native: 입력 추적 불완전: {"; ".join(gaps[:5])}', file=sys.stderr)
    return complete


def write_trace(target, files, complete):
    target.write_text(json.dumps({'files': files, 'complete': complete}), encoding='utf-8')


def judge(tally, code):
    # A reproduction seed alone cannot tell a Rust assertion from a panic inside the generator.
    problems = tally.problems
    if tally.unproven:
        problems = [f'단언 위반으로 확인할 수 없는 실패 {tally.unproven}개', *problems]
    if tally.failed:
        return 'failed', '; '.join([f'테스트 {tally.failed}개 실패', *problems[:3]])
    if problems:
        return 'not_run', '; '.join(problems[:3])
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
        for name in ('FORMAL_WORKLOAD', 'FORMAL_READS'):
            if name in os.environ:
                Path(os.environ[name]).unlink(missing_ok=True)
        env = dict(os.environ)
        del env['FORMAL_RESULT']  # Only the adapter writes the result.
        with tempfile.TemporaryDirectory(prefix='formal-native-') as directory:
            folder = Path(directory).resolve()
            (folder / 'parts').mkdir()
            env['FORMAL_PARTS'] = str(folder / 'parts')
            code = MODES[mode](command, env, folder, tally)
            complete = collect_evidence(mode, folder, env, tally)
        status, why = judge(tally, code)
        if complete is not None and status != 'not_run' and not (tally.problems or tally.unproven):
            write_trace(Path(env['FORMAL_READS']), complete, True)
    except (OSError, ValueError) as error:
        # A trace the command wrote itself must not survive as complete.
        if trace := os.environ.get('FORMAL_READS'):
            with suppress(OSError):
                Path(trace).unlink(missing_ok=True)
        # Keep an assertion failure already seen; anything else is not a verdict.
        tally.problems.append(str(error))
        status, why = judge(tally, None)
    result = {'check': check, 'status': status, 'collected': tally.collected,
              'executed': tally.executed, 'skipped': tally.skipped}
    if status == 'passed' and (ids := tally.ids) is not None:
        if tally.times is None:
            result['test_ids'] = ids
        # A fixed check need not register IDs, so names the common validation rejects are left out.
        elif len(set(ids)) == len(ids) == tally.collected and all(test and test == test.strip() for test in ids):
            result['test_ids'] = ids
            if all(tally.times.get(test) is not None for test in ids):
                result['test_ns'] = {test: tally.times[test] for test in ids}
    if tally.observations:
        result['tool_observations'] = tally.observations
    if why:
        result['reason'] = why
        print(f'formal_native: {check} {status}: {why}', file=sys.stderr)
    if status == 'failed':
        result['replay'] = subprocess.list2cmdline(command) if os.name == 'nt' else shlex.join(command)
        if tally.replay:
            result['replay'] += '\n' + '\n'.join(tally.replay)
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
