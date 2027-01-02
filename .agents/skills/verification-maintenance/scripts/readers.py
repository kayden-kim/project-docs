"""Read the verdict of every test from one run's own report. Nothing here is typed in by hand.

    from readers import FORMATS, parse_results
    parse_results('junit', Path('before/junit.xml'))
    # {'cases': {id: 'passed'|'failed'|'error'|'skipped'|'flaky'|'expected_failure'}, 'workload': {id: {...}},
    #  'reused': bool, 'timings': {id: {'duration_ms', 'attempts', 'retry_ms'}}, 'violations': {id: str}}

`failed` is a test that ran and was refuted. `error` is a test without a verdict: setup, load, tool and crash
errors, timeouts, and exceptions that no assertion raised, as far as the report separates them from a failure.
A violation proven in the same test wins over an error.
A test that needed a second attempt is `flaky`, never `passed`. A test marked to fail that did fail is
`expected_failure`, because its assertion does not hold; one that passes unexpectedly keeps the verdict of its
runner. Only marks in the report count: Vitest `test.fails`, Jest `test.failing` before version 30 and a
non-strict pytest XPASS are written as ordinary passes. A malformed, contradictory or partial report,
and an ID that names two tests, is a ValueError instead of a shorter list. A file, suite or package that failed
outside its tests is an `error` case of its own. `workload` holds the volume of formal and property checks without
any time, and is empty for other formats. `reused` means that at least one verdict came from an earlier run.

`violations` names what a `failed` test refuted. A failure without an entry blocks like any other, but proves no
particular violation: the runner did not say what failed, or its attempts failed in different ways. The name is one
line of the report without source positions, stack traces, colors and the checkout path. Compared values follow when
that line lacks them. At most LIMIT characters are kept. It comes from:

    junit        the message of a <failure>, else its first text, when the report shows that an assertion or an
                 expected exception failed: an assertion class as the type, an assertion error at the start of the
                 message or text, a comparison that pytest, GoogleTest, Rust or `expect` words in its own way, or
                 the cause that node:test prints. Many runners write every exception as <failure>, so any other one
                 is `failed` without a violation, and so is free text without a type. A failure of a hook or of a
                 whole class, as far as the runner marks it, is `error`.
    jest/vitest  an assertion error. Built-in errors such as TypeError are `error`; any other exception is `failed`
                 without a violation, and so is a fast-check failure unless its report prints the error after `Got`.
    playwright   the same for each attempt with the status `failed`. A `timedOut` attempt is `error`.
    go           the attribute `formal.violation`, else the first t.Error or t.Fatal, which Go 1.27 marks in its events.
    formal       `violation` of the check, else the line of `replay` that says what `is violated`.
    properties   the same, else the first line of `replay` after the command.

`timings` holds only what the report measured, in ms: `duration_ms` is the sum of all attempts, and `retry_ms` the part
after the first one. Vitest and a single JUnit record do not say how many attempts they cover. Jest times the last
attempt only, so a test with retries has no duration. The time of a Go test includes its subtests, and a cached one
has none. Receipts keep their time in their own `run`.
"""

from collections import Counter
from functools import partial
import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from xml.etree import ElementTree


SUITES = ('testsuites', 'testsuite')
RETRIED = {'flakyFailure', 'flakyError', 'rerunFailure', 'rerunError'}
XFAIL = {'pytest.xfail', 'XFAIL'}  # The type of <skipped> in pytest and unittest-xml-reporting.
NOT_RUN = {'notrun', 'disabled'}  # GoogleTest and CTest mark a disabled test only in its status attribute.
BROKEN = {'failed', 'error'}
# Jest reports a skipped test as pending. In Vitest pending means that the test never finished.
JEST = {'passed': 'passed', 'failed': 'failed', 'pending': 'skipped', 'skipped': 'skipped',
        'disabled': 'skipped', 'todo': 'skipped'}
VITEST = {'passed': 'passed', 'failed': 'failed', 'skipped': 'skipped', 'todo': 'skipped'}
PLAYWRIGHT = {'expected': 'passed', 'unexpected': 'failed', 'flaky': 'flaky', 'skipped': 'skipped'}
# What an `expected` outcome proves depends on the status that the test was expected to end with.
EXPECTED = {'passed': 'passed', 'failed': 'expected_failure'}
GO = {'pass': 'passed', 'fail': 'failed', 'skip': 'skipped'}
# The runner says `failed` only for a violation. Anything without a verdict is `not_run`.
RECEIPT = {'passed', 'failed', 'not_run'}
# One receipt holds a single run scope, which every selected group repeats as its first part.
SCOPES = {'results': {'formal'}, 'properties': {'properties', 'properties-extended'}}
COUNTS = {'cases', 'rejected', 'states', 'proofs', 'depth', 'depth_limit', 'max_sequence', 'sequence_limit',
          'concurrency'}
CHILD_KINDS = {'test', 'scenario', 'build', 'wait'}

ANSI = re.compile(r'\x1b\[[0-9;]*m')
ADDRESS = re.compile(r'(?<=\bat )0x[0-9a-fA-F]+')  # The default repr of a Python object.
LOCATION = re.compile(r'^(?:[A-Za-z]:)?[^\s:]+\.\w+:\d+(?::\d+)?(?::\s*|\s*$)')
PLACE = re.compile(r"thread '.*' (?:\(\d+\) )?panicked at .+:\d+:\d+:?$|Error Trace:")
# These headlines name the comparison but not the values: Jest and Playwright, node:assert in Jest, and Rust.
UNVALUED = re.compile(r'\bexpect(?:\.\w+)*\(|^assert(?:\.\w+)*\(received|^assertion `.*` failed')
VALUE = re.compile(r'(?:expected|received|actual|locator|left|right)\b.*:|[-+] ', re.IGNORECASE)
# Stack frames, retry logs and source excerpts.
STOP = re.compile(r'at \S.*:\d+|call log:|(?:> ?)?\d+ \|', re.IGNORECASE)
# A <failure> that says how the test ended, not what it found.
UNPROVEN = re.compile(r'(?:test|script|benchmark) (?:timeout|abort)(?: \(leaked handles\))?|flaky failure|Timeout'
                      r'|FAILURE|Failed(?:: Timeout.*)?|\[XPASS\(strict\)\].*', re.DOTALL)
SECONDS = re.compile(r'\d+(?:\.\d*)?(?:[eE][-+]?\d+)?|[1-9]\d{0,2}(?:,\d{3})+\.\d+')  # Surefire may group digits.
ASSERTED = re.compile(r'^(?:\w*AssertionError\b|(?:error: )?(?:Timed out \d+ms waiting for )?expect(?:\.\w+)*\('
                      r'|assert(?:\.\w+)*\(received|error: Snapshot .* mismatched'
                      r'|error: Property failed by returning false)',
                      re.MULTILINE | re.IGNORECASE)
PROPERTY = re.compile(r'(?:Error: )?Property failed after .*?(?:^Got (.*)|\Z)', re.MULTILINE | re.DOTALL)
EXECUTION = re.compile(
    r'(?:Uncaught )?(?:Type|Reference|Syntax|Range|Eval|URI|\w*Timeout)Error\b'
    r'|(?:Error: )?(?:thrown: "?)?(?:Exceeded timeout of \d+ ?ms|(?:Test|Hook) timed out in \d+ ?ms)'
    r'|Error: (?:browserType\.|worker process exited unexpectedly|.*\b(?:net::ERR_|NS_ERROR_))'
    r'|Error: (?:Property could not start|Failed to run property, too many pre-condition failures)')
# A type that names a class, other than the plain Error of JavaScript, which `expect` also throws.
CLASS = re.compile(r'(?!Error$)\S*(?:[.:$\\]\S+|Error|Exception|Exit|Interrupt|Iteration|Warning)')
# Classes that only a violated expectation raises: JUnit, opentest4j, AssertJ, Mockito, PHPUnit and RSpec.
EXPECTATION = re.compile(r'(?:.*[.:$\\])?(?:\w*Assert\w*|ComparisonFailure|MultipleFailuresError|Expectation\w+)'
                         r'|.*\.exceptions\.verification\..+')
# How a runner words a violated expectation when no type names its class. pytest.fail and pytest.raises say `Failed`.
CLAIMED = re.compile(r'(?:Uncaught )?[\w.$]*Assert\w*(?: \[\w+\])?:|assert |assertion .*failed'
                     r'|Failed: (?!async def )|note: test did not panic as expected')
GTEST = re.compile(r'(?:[A-Za-z]:)?[^\s:]+\.\w+:\d+')  # GoogleTest starts with the bare position of the expectation.
NODE_CAUSE = re.compile(r'\bcause: \[?(?:\w*AssertionError\b|Error: expect\()')
PROPERTY_CAUSE = re.compile(r'\[cause\]: (\w*AssertionError\b|Error: expect\()')
NO_INPUTS = re.compile(r'(?:Error: )?Failed to run property, too many pre-condition failures'
                       r'|hypothesis\.errors\.(?:FailedHealthCheck|Unsatisfiable):')
# The type that node:test gives to a failure outside the test body.
NODE_OUTSIDE = {'hookFailed', 'cancelledByParent', 'testTimeoutFailure', 'testAborted', 'parentAlreadyFinished'}
# Gradle names the setup or teardown of a whole class like a test. Surefire leaves that name empty.
CLASS_LEVEL = {'initializationError', 'executionError', 'classMethod'}
# Rapid sends failures and generator errors through t.Error. Trial counts change on replay.
RAPID = re.compile(r'\[rapid\] (?:failed(?: after \d+ tests?)?: |(?P<error>panic(?: after \d+ tests?)?: |only generated )|(?P<flaky>flaky test))')
VIOLATED = re.compile(r'\b(?:is|are|was|were) violated\b|\bDeadlock reached\b')


def unique_keys(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f'중복 키: {key}')
        data[key] = value
    return data


def not_a_number(value):
    raise ValueError(f'JSON 숫자가 아닙니다: {value}')


def decode(text):
    return json.loads(text, object_pairs_hook=unique_keys, parse_constant=not_a_number)


def count(value, where):
    if type(value) is not int or value < 0:
        raise ValueError(f'{where}: 0 이상의 정수가 필요합니다')
    return value


class Report:
    def __init__(self):
        self.cases, self.workload, self.timings, self.violations = {}, {}, {}, {}
        self.reused = False

    def add(self, test, status, violation=None, timing=None):
        if not test.strip():
            raise ValueError('이름 없는 시험 결과입니다')
        if test in self.cases:
            raise ValueError(f'중복 시험 ID: {test}')
        self.cases[test] = status
        if violation and status == 'failed':
            self.violations[test] = violation
        if timing and status != 'skipped':
            self.timings[test] = timing


def settle(test, attempts, *, hidden=False):
    """One verdict for repeated records. `hidden` reports omit the failure that caused a retry."""
    *earlier, last = attempts
    if last in BROKEN:
        return 'failed' if 'failed' in attempts else 'error'
    if not earlier:
        return last
    if hidden or (BROKEN | {'flaky'}).issuperset(earlier):
        return 'flaky'
    raise ValueError(f'중복 시험 ID 또는 반복 실행: {test}')


def agreed(violations):
    """The violation that every failed attempt shows, or None."""
    found = set(violations)
    return found.pop() if len(found) == 1 else None


def number(value, scale=1):
    """A reported time in ms. A missing or impossible time is unknown; it does not spoil the verdict."""
    return value * scale if type(value) in (int, float) and 0 <= value < float('inf') else None


def spent(times, *, known=True):
    """The cost of all attempts in order. `known` means that the report shows every attempt."""
    timing = {}
    if None not in times:
        timing['duration_ms'] = round(sum(times), 3)
    if known:
        timing['attempts'] = len(times)
        if None not in times[1:]:
            timing['retry_ms'] = round(sum(times[1:]), 3)
    return timing


def identity(text):
    """The first line that says what was violated, with the compared values if it lacks them, or None."""
    lines = ANSI.sub('', text).strip().splitlines()
    if lines and lines[0].startswith('Traceback '):
        lines = [line for line in lines[1:] if not line[:1].isspace()]
    for index, line in enumerate(lines, 1):
        head = ' '.join(LOCATION.sub('', line.strip(), count=1).split())
        if head and not PLACE.match(head):
            break
    else:
        return None
    values, whole = [], head.endswith(':')
    if whole or UNVALUED.search(head):
        for line in map(str.strip, lines[index:]):
            if whole and values and not line or STOP.match(line):
                break
            if not line:
                continue  # node:assert leaves an empty line before the values.
            if whole or VALUE.match(line) or values and values[-1].endswith(':'):
                values.append(line)
    return ADDRESS.sub('0x', ' '.join(' '.join([head, *values]).split()))


def portable(violation, root):
    """A trial copy has another path than the original, so the checkout path cannot be part of a violation."""
    if root is not None:
        for base in {Path(root).absolute(), Path(root).resolve()}:
            for folder in {str(base), base.as_posix()}:
                for end in '/\\':
                    violation = violation.replace(folder + end, '')
    if len(violation) > 300:
        # Keep the complete identity even when the compared values differ only at the end.
        return violation[:220].rstrip() + ' … sha256:' + hashlib.sha256(violation.encode()).hexdigest()
    return violation


def titled(*titles):
    return ' > '.join(filter(None, titles))


def source_id(name, root):
    """A POSIX path, relative to `root` when given so that two checkouts of one project compare equal."""
    flavour = PureWindowsPath if re.match(r'[A-Za-z]:[\\/]|\\\\', name) else PurePosixPath
    source = flavour(name)
    if root is None or not source.is_absolute():
        return source.as_posix()
    for base in (Path(root).absolute(), Path(root).resolve()):
        if source.is_relative_to(flavour(str(base))):
            return source.relative_to(flavour(str(base))).as_posix()
    raise ValueError(f'기준 폴더 밖의 시험 파일: {name}')


def seconds(text):
    return number(float(text.replace(',', '')), 1000) if text and SECONDS.fullmatch(text) else None


def asserted(message, text, kind):
    """Whether a <failure> shows that an expectation was violated, and not only that something was thrown."""
    if CLASS.fullmatch(kind):
        return EXPECTATION.fullmatch(kind) is not None
    if "failureType: '" in text:
        return NODE_CAUSE.search(text) is not None
    heads = [identity(part) or '' for part in (message, text)]
    return (any(CLAIMED.match(head) or ASSERTED.match(head) for head in heads)
            or GTEST.fullmatch(message.partition('\n')[0]) is not None)


def junit_violation(failure):
    message, text, kind = (failure.get('message') or '').strip(), failure.text or '', failure.get('type') or ''
    if UNPROVEN.fullmatch(message) or UNPROVEN.fullmatch(kind):
        return None
    if PROPERTY.match(message):  # fast-check, whose own error says only that some input failed.
        if found := PROPERTY_CAUSE.search(text):  # node:test retains the actual assertion in the nested cause.
            return identity(text[found.start(1):])
        return thrown([message])[1]
    violation = identity(message) or identity(text)
    # An exception type alone cannot distinguish two assertions in the same test.
    if (not violation or re.fullmatch(r'(?:Uncaught )?[\w.$]*AssertionError:?', violation)
            or not asserted(message, text, kind)):
        return None
    return re.sub(r'(?<=did not panic as expected) at .+:\d+:\d+$', '', violation)


def junit_case(case):
    """The ID, verdict, violation and the time of each attempt.

    scripts/formal_native.py judges one record alike, except that it takes a failed hook or class for a violation.
    """
    tags = {child.tag for child in case}
    failures = case.findall('failure')
    todo = any(child.tag == 'skipped' and child.get('type') == 'todo' for child in case)
    if 'error' in tags:
        status = 'error'
    elif failures and not todo:  # node:test runs a todo, but its failure does not fail the run.
        outside = (not case.get('name') or case.get('name') in CLASS_LEVEL
                   or all(failure.get('type') in NODE_OUTSIDE or NO_INPUTS.match(failure.get('message') or '')
                          for failure in failures))
        status = 'error' if outside else 'failed'
    elif tags & RETRIED:
        status = 'flaky'
    elif any(child.tag == 'skipped' and child.get('type') in XFAIL for child in case):
        status = 'expected_failure'
    else:
        status = 'skipped' if 'skipped' in tags or case.get('status') in NOT_RUN else 'passed'
    # Surefire reports a class that failed or was disabled as a whole without a test name.
    if not case.get('name') and status == 'passed':
        raise ValueError('이름 없는 시험이 통과로 기록됐습니다')
    # Vitest adds the failure of a hook after that of the test, and pytest one that only counts failed subtests.
    violation = next(filter(None, map(junit_violation, failures)), None) if status == 'failed' else None
    # Surefire and nextest time a flaky test by the attempt that passed, and a failed one by its first attempt.
    times = [seconds(case.get('time'))]
    times[:0] = [seconds(child.get('time')) for child in case if child.tag.startswith('flaky')]
    times += [seconds(child.get('time')) for child in case if child.tag.startswith('rerun')]
    return '.'.join(filter(None, (case.get('classname'), case.get('name')))), status, violation, times


def junit_file(path, report):
    try:
        tree = ElementTree.parse(path).getroot()
    except ElementTree.ParseError as error:
        raise ValueError(f'{path.name}: 불완전하거나 잘못된 XML: {error}') from error
    if tree.tag not in SUITES:
        raise ValueError(f'{path.name}: JUnit 보고서가 아닙니다: <{tree.tag}>')
    suites = [element for element in tree.iter() if element.tag in SUITES]
    # pytest also counts subtests and teardown errors in `tests`. pytest-rerunfailures repeats the test case
    # without its failure, so a repeated pass is a retry there and an ambiguous name anywhere else.
    pytest = tree.get('name') == 'pytest tests' or any(suite.get('name') == 'pytest' for suite in suites)
    # Some tools report a collection or setup failure on the suite, outside any test case.
    broken = {suite for suite in suites if any(child.tag in ('failure', 'error') for child in suite)}
    records = {case: junit_case(case) for case in tree.iter('testcase')}
    for suite in suites:
        rows = [records[case] for case in suite.iter('testcase')]
        where = suite.get('name') or path.name
        if suite.get('tests') is not None:
            declared = int(suite.get('tests'))
            if declared < len({row[0] for row in rows}) or (declared > len(rows) and not pytest):
                raise ValueError(f'{where}: 선언한 시험 수({declared})와 기록한 시험 수({len(rows)})가 다릅니다')
        failures = any(element.tag in ('failure', 'error') for element in suite.iter())
        # The summary counts an expected failure as skipped.
        skips = any(row[1] in ('skipped', 'expected_failure') for row in rows)
        for found, names in ((failures, ('failures', 'errors')), (skips, ('skipped', 'disabled'))):
            if not found and any(int(suite.get(name) or 0) for name in names):
                raise ValueError(f'{where}: 요약의 {"·".join(names)} 건수에 해당하는 시험이 없습니다')
        if suite in broken:
            report.add(where, 'error')
    attempts = {}
    for test, *row in records.values():
        attempts.setdefault(test, []).append(row)
    for test, rows in attempts.items():
        statuses = [status for status, *_ in rows]
        times = [time for *_, each in rows for time in each]
        # Records that all failed may also be two tests of one name, or a test and its teardown in pytest.
        known = len(times) > 1 and (len(rows) == 1 or 'passed' in statuses)
        # A separate teardown error neither identifies nor erases an observed assertion.
        violation = agreed(v for status, v, _ in rows if status == 'failed')
        report.add(test, settle(test, statuses, hidden=pytest), violation, spent(times, known=known))


def junit(path, root):
    """One report, or a directory with one XML file per class as Surefire and Gradle write them."""
    report = Report()
    for file in sorted(path.glob('*.xml')) if path.is_dir() else [path]:
        junit_file(file, report)
    return report


def thrown(messages):
    """The verdict and violation of one failed attempt, from the texts of the errors that it ended with."""
    texts = []
    for message in messages:
        text = ANSI.sub('', message).strip()
        # fast-check hides what the property threw, which may be no assertion at all, unless it prints it.
        if found := PROPERTY.match(text):
            text = (found[1] or '').strip()
        texts.append(text)
    for text in texts:
        # Jest says so when the assertion itself was called with a value that it cannot compare.
        if ASSERTED.search(text) and '\nMatcher error' not in text:
            return 'failed', identity(text)
    return 'error' if texts and all(map(EXECUTION.match, texts)) else 'failed', None


def javascript(path, root, *, statuses):
    data = decode(path.read_text(encoding='utf-8-sig'))
    if data.get('wasInterrupted'):
        raise ValueError('중단된 실행입니다')
    report, totals = Report(), Counter()
    for suite in data['testResults']:
        source, outcome, items = source_id(suite['name'], root), suite['status'], suite['assertionResults']
        if outcome not in ('passed', 'failed', 'skipped', 'focused'):
            raise ValueError(f'{source}: 알 수 없는 파일 상태: {outcome}')
        violated = False
        for item in items:
            test = f"{source}::{titled(*item['ancestorTitles'], item['title'])}"
            status = statuses.get(item['status'])
            if status is None:
                raise ValueError(f"{test}: 끝나지 않았거나 알 수 없는 상태: {item['status']}")
            totals[status] += 1
            violation = None
            # Jest counts attempts. Vitest keeps the errors of earlier attempts on a passing test.
            if status == 'failed':
                violated = True
                status, violation = thrown(item.get('failureMessages') or ())
            elif status == 'passed' and (item.get('invocations', 1) != 1 or item.get('retryReasons')
                                         or item.get('failureMessages')):
                status = 'flaky'
            elif status == 'passed' and item.get('failing'):
                status = 'expected_failure'  # Jest inverts the verdict of `test.failing`.
            times, attempts = [number(item.get('duration'))], item.get('invocations')
            known = type(attempts) is int and attempts > 0
            # Jest restarts the clock for each attempt. Only the last duration is available.
            timing = {'attempts': attempts} if known and attempts > 1 else spent(times, known=known)
            if attempts == 2 and times[0] is not None:
                timing['retry_ms'] = times[0]
            report.add(test, status, violation, timing)
        if outcome == 'failed' and not violated:
            report.add(source, 'error')  # Load, compile or hook failure.
        elif not items:
            if outcome != 'skipped':
                raise ValueError(f'{source}: 시험 0건을 통과로 기록했습니다')
            report.add(source, 'skipped')
    for name, actual in (('numTotalTests', totals.total()), ('numPassedTests', totals['passed']),
                         ('numFailedTests', totals['failed'])):
        if count(data[name], name) != actual:
            raise ValueError(f'{name}: 요약({data[name]})과 기록한 시험({actual})이 다릅니다')
    if data['success'] is not BROKEN.isdisjoint(report.cases.values()):
        raise ValueError('success가 시험별 결과와 다릅니다')
    return report


def playwright_failure(results):
    """The verdict and violation of a test that never ended as expected."""
    found = []
    for result in results:
        if result['status'] == 'failed':
            errors = result.get('errors') or [result.get('error') or {}]
            found.append(thrown([error.get('message') or '' for error in errors]))
        else:  # A pass is unexpected only for a test that should fail. Anything else has no verdict.
            found.append(('failed' if result['status'] == 'passed' else 'error', None))
    violations = [violation for status, violation in found if status == 'failed']
    return ('failed' if violations else 'error'), agreed(violations)


def playwright(path, root):
    data = decode(path.read_text(encoding='utf-8-sig'))
    if data['errors']:
        raise ValueError(f"시험 밖의 실행 오류 또는 조기 중단 {len(data['errors'])}건")
    if (data['config'].get('shard') or {}).get('total', 1) != 1:
        raise ValueError('분할 실행의 일부입니다. merge-reports로 합친 결과가 필요합니다')
    report, totals = Report(), Counter()

    def visit(suite, titles):
        for spec in suite['specs']:
            for item in spec['tests']:
                test = '::'.join(filter(None, (item['projectName'], spec['file'], titled(*titles, spec['title']))))
                outcome, attempts = item['status'], [result.get('status') for result in item['results']]
                if outcome not in PLAYWRIGHT or None in attempts or 'interrupted' in attempts:
                    raise ValueError(f'{test}: 끝나지 않았거나 알 수 없는 결과: {outcome}')
                totals[outcome] += 1
                status, violation = PLAYWRIGHT[outcome], None
                if status == 'failed':
                    status, violation = playwright_failure(item['results'])
                elif status == 'passed':
                    expected = item['expectedStatus']
                    if expected not in EXPECTED or not attempts or attempts[-1] != expected:
                        raise ValueError(f'{test}: 기대한 판정을 뒷받침하는 실행 결과가 없습니다')
                    status = 'flaky' if len(attempts) > 1 else EXPECTED[expected]
                times = [number(result.get('duration')) for result in item['results']]
                report.add(test, status, violation, spent(times) if times else None)
        for child in suite.get('suites', ()):
            visit(child, [*titles, child['title']])

    for suite in data['suites']:  # One per file, titled with the file that each spec already names.
        visit(suite, [])
    for outcome in PLAYWRIGHT:
        if count(data['stats'][outcome], f'stats.{outcome}') != totals[outcome]:
            raise ValueError(f'stats.{outcome}: 요약과 기록한 시험 수가 다릅니다')
    return report


class GoAttempt:
    """One run of a Go test or package. Its status is None until it reports one."""

    def __init__(self):
        self.status = self.ms = self.declared = None
        self.errors, self.text = 0, []
        self.panicked = self.crashed = False

    def observe(self, event):
        """Keep the declared violation, the first reported error, and whether a panic ended the test."""
        kind, output = event.get('OutputType'), event.get('Output', '')
        if event['Action'] == 'attr' and event.get('Key') == 'formal.violation':
            self.declared = event.get('Value', '').strip()
        elif kind in ('error', 'error-continue'):
            self.errors += kind == 'error'
            if self.errors == 1:
                self.text.append(output)
        elif output.startswith('panic: '):
            self.panicked = True
        elif self.panicked and re.match(r'goroutine \d+ .*\[', output):
            self.crashed = True  # A test may print the first line itself.

    def verdict(self):
        if self.status != 'failed':
            return self.status or 'error', None  # A crash or os.Exit ends the package before its test can report.
        if self.crashed and not (self.declared or self.errors):
            return 'error', None
        if self.declared:
            return 'failed', self.declared
        violation = identity(''.join(self.text)) or ''
        if rapid := RAPID.match(violation):
            if rapid['error']:
                return 'error', None
            violation = '' if rapid['flaky'] else violation[rapid.end():]
        return 'failed', violation or None


def go(path, root):
    tests, packages, cached = {}, {}, set()
    broken = False
    with path.open(encoding='utf-8-sig') as lines:
        for line_number, line in enumerate(lines, 1):
            try:
                event = decode(line)
            except ValueError as error:
                raise ValueError(f'{line_number}행: go test -json 이벤트가 아니거나 잘렸습니다') from error
            action, package, test = event['Action'], event.get('Package'), event.get('Test')
            if not package:
                if not action.startswith('build-'):
                    raise ValueError(f'{line_number}행: 패키지 없는 이벤트: {action}')
                broken |= action == 'build-fail'
                continue
            attempts = packages.setdefault(package, [])
            if test:
                attempts = tests.setdefault((package, test), [])
            elif event.get('Output', '').startswith(f'ok  \t{package}\t(cached)'):
                cached.add(package)
            if action == ('run' if test else 'start'):
                attempts.append(GoAttempt())
            elif action in GO:
                if not attempts or attempts[-1].status is not None:
                    if test:
                        raise ValueError(f'{line_number}행: 시작 기록 없는 시험 결과: {package}::{test}')
                    attempts.append(GoAttempt())
                attempts[-1].status, attempts[-1].ms = GO[action], number(event.get('Elapsed'), 1000)
            elif test and attempts:
                attempts[-1].observe(event)
    verdicts = {package: [attempt.status for attempt in attempts] for package, attempts in packages.items()}
    for package, statuses in verdicts.items():
        if not statuses or None in statuses:
            raise ValueError(f'끝나지 않은 패키지: {package}')
    report, violated, below = Report(), set(), {}
    report.reused = bool(cached)
    # A failed subtest also fails its parents, so the deepest tests are judged first.
    for (package, name), attempts in sorted(tests.items(), key=lambda row: row[0][1].count('/'), reverse=True):
        test = f'{package}::{name}'
        attempts = attempts or [GoAttempt()]
        if any(attempt.status is None for attempt in attempts) and 'failed' not in verdicts[package]:
            raise ValueError(f'끝나지 않은 시험: {test}')
        if any(attempt.declared is not None and attempt.status in ('passed', 'skipped') for attempt in attempts):
            raise ValueError(f'위반 근거와 판정이 다릅니다: {test}')
        found = [attempt.verdict() for attempt in attempts]
        status = settle(test, [status for status, _ in found])
        parents = [(package, name[:slash.start()]) for slash in re.finditer('/', name)]
        if status == 'failed' and not any(attempt.declared or attempt.errors for attempt in attempts):
            if beneath := below.get((package, name)):
                status = 'failed' if 'failed' in beneath else 'error'
            # Go marks the subtest that panicked as failed, and prints the panic under its parent.
            elif any(attempt.crashed for parent in parents for attempt in tests.get(parent, ())):
                status = 'error'
        if status in BROKEN:
            for parent in parents:
                below.setdefault(parent, set()).add(status)
        if any(status in BROKEN for status, _ in found):
            violated.add(package)
        report.add(test, status, agreed(violation for status, violation in found if status == 'failed'),
                   None if package in cached else spent([attempt.ms for attempt in attempts]))
    for package, statuses in verdicts.items():
        if 'failed' in statuses and package not in violated:  # Build, init or TestMain failure.
            report.add(package, settle(package, ['error' if status == 'failed' else status for status in statuses]))
    if broken and not any('failed' in statuses for statuses in verdicts.values()):
        raise ValueError('빌드 실패에 해당하는 패키지 결과가 없습니다')
    return report


def amount(value, where):
    """Copy counts, names and bounds in a stable order, so that equal work compares equal."""
    if isinstance(value, dict):
        return {key: amount(value[key], f'{where}.{key}') for key in sorted(value)}
    if isinstance(value, list):
        rows = {json.dumps(row, sort_keys=True): row for row in (amount(row, where) for row in value)}
        if len(rows) != len(value):
            raise ValueError(f'{where}: 중복 항목')
        return [rows[key] for key in sorted(rows)]
    if isinstance(value, str) and value.strip():
        return value
    return count(value, where)


def contradiction(work, passed):
    """Why these measurements cannot describe one run, or None. The runner's own contract has the same rules.

    A missing total is a KeyError, and a value of another type a TypeError or AttributeError.
    """
    names = (*work.get('test_ids', ()), *work.get('checked_predicates', ()), work.get('bounds', ''))
    if (any(type(work[key]) is not int for key in COUNTS & work.keys())
            or any(not isinstance(name, str) for name in names)):
        return '건수는 정수, 이름과 범위는 문자열이어야 합니다'
    if 'test_ids' in work and len(work['test_ids']) != work['collected']:
        return '시험 ID와 수집 건수가 다릅니다'
    for hits, total in (('class_hits', 'cases'), ('state_hits', 'states')):
        if hits in work and max(work[hits].values(), default=0) > work[total]:
            return f'{hits}: 도달 건수가 {total}보다 많습니다'
    for reached, limit in (('depth', 'depth_limit'), ('max_sequence', 'sequence_limit')):
        if {reached, limit} <= work.keys() and work[reached] > work[limit]:
            return f'{reached} 값이 {limit}보다 큽니다'
    if 'cases' not in work and not {'rejected', 'max_sequence'}.isdisjoint(work):
        return '거절 수와 시퀀스 길이에는 판정한 cases가 필요합니다'
    if 'test_cases' in work:
        counts = work['test_cases']
        if not counts or sum(counts.values()) != work['cases']:
            return '시험별 판정 건수의 합이 전체 사례 수와 다릅니다'
        # A failed run stops early, so it may leave tests uncounted or without an ID list.
        if passed and (counts.keys() != set(work.get('test_ids', ())) or 0 in counts.values()):
            return '통과한 모든 시험 ID에 한 건 이상의 판정이 필요합니다'
    if 'test_class_hits' in work:
        rows, counts = work['test_class_hits'], work['test_cases']
        if (rows.keys() != counts.keys()
                or any(max(row.values(), default=0) > counts[test] for test, row in rows.items())
                or sum((Counter(row) for row in rows.values()), Counter()) != Counter(work['class_hits'])):
            return '시험별 분류 도달 건수가 시험별 판정 또는 전체 분류 건수와 다릅니다'
    if 'checked_predicates' in work and (len(work['checked_predicates']) != work['proofs'] if 'proofs' in work
                                         else 'states' not in work):
        return '확인한 명제에 해당하는 증명 건수 또는 상태 수가 없습니다'
    if 'children' in work:
        children = {(child['kind'], child['id']) for child in work['children']}
        if not children or len(children) != len(work['children']) or not {kind for kind, _ in children} <= CHILD_KINDS:
            return '하위 측정이 비었거나 중복 또는 알 수 없는 종류입니다'
    if passed and 0 in (work.get(key) for key in ('cases', 'states', 'proofs')):
        return '실제 검사 0건을 통과로 기록했습니다'
    return None


def volume(item, check):
    """What a check covered: its tests and the runner's workload without any duration."""
    measured = item['run'].get('workload', {})
    work = {key: value for key, value in measured.items() if not key.endswith('_ns')}
    if 'children' in work:
        work['children'] = [{key: value for key, value in child.items() if key != 'duration_ns'}
                            for child in work['children']]
    work['collected'] = item['collected']
    if 'test_ids' in item:
        work['test_ids'] = item['test_ids']
    work = amount(work, check)
    if problem := contradiction(work, item['status'] == 'passed'):
        raise ValueError(f'{check}: {problem}')
    return work


def receipt_violation(item, implementation):
    """What the check refuted. A replay command alone says how to repeat a run, not what it found."""
    if 'violation' in item:
        return identity(item['violation'])
    replay = item.get('replay', '')
    if line := next(filter(VIOLATED.search, replay.splitlines()), None):
        return identity(line)
    return identity(replay.partition('\n')[2]) if implementation else None


def receipt(path, root, *, axis):
    """The batch receipt of scripts/formal.py: .work/reports/formal/{formal,properties,properties-extended}.json."""
    data = decode(path.read_text(encoding='utf-8-sig'))
    implementation = axis == 'properties'
    if data['results' if implementation else 'properties'] or ('selection' in data) != implementation:
        raise ValueError('다른 검증 종류의 실행 기록입니다')
    if 'inventory_hash' not in data:
        # Without it a partial step would look like a project that adopted no rules.
        raise ValueError('규칙 목록 지문(inventory_hash) 항목이 없습니다')
    metrics = data['metrics']
    if count(metrics['excluded'], 'excluded'):
        raise ValueError(f"일부만 실행한 기록입니다: 제외한 검사 {metrics['excluded']}개")
    # A change or subsystem selection excludes nothing it counts, yet it says nothing about the other checks.
    if metrics.get('target') is not None or implementation and data['selection']['mode'] != 'all':
        raise ValueError('일부만 선택한 기록입니다. 전체 실행 결과가 필요합니다')
    scopes = {group.partition('/')[0] for group in data['selection']['groups']} if implementation else {'formal'}
    if len(scopes) != 1 or not scopes <= SCOPES[axis]:
        raise ValueError('한 실행 범위의 검사 묶음이 필요합니다')
    report, origins, runs, batched = Report(), Counter(), set(), set()
    for check, item in data[axis].items():
        run, status = item['run'], item['status']
        collected, executed, skipped = (count(item[key], f'{check}.{key}')
                                        for key in ('collected', 'executed', 'skipped'))
        if (status not in RECEIPT or executed + skipped > collected or status != 'not_run' and not executed
                or status == 'passed' and executed != collected):
            raise ValueError(f'{check}: 판정과 수집·실행 건수가 맞지 않습니다')
        origin = run['origin']
        if (origin not in ('executed', 'reused') or origin == 'reused' and status != 'passed'
                or run['scope'] not in scopes or run['revision'] != data['revision']):
            raise ValueError(f'{check}: 이번 실행 기록의 범위·버전·출처와 맞지 않습니다')
        # An incomplete input trace leaves a fresh verdict valid, but that verdict cannot be reused.
        if type(run['observed']) is not bool or origin == 'reused' and (implementation or not run['observed']):
            raise ValueError(f'{check}: 입력을 모두 관찰한 설계 검사만 재사용할 수 있습니다')
        if 'source_revision' in run and (origin != 'reused' or run['source_revision'] in (None, data['revision'])):
            raise ValueError(f'{check}: 원본 버전은 다른 버전의 결과를 재사용할 때만 기록합니다')
        if 'batch_id' in run and (not implementation or run['batch_id'] != run['id']):
            raise ValueError(f'{check}: 실행 묶음(batch_id)이 이번 구현 실행과 다릅니다')
        batched.add('batch_id' in run)
        origins[origin] += 1
        if origin == 'executed':
            runs.add((run['id'], run['scope']))
        report.reused |= origin == 'reused' or bool(item.get('tool_observations', {}).get('go_test_cached'))
        if status == 'not_run':  # Only marks in the tests can explain a missing verdict. Otherwise something broke.
            status = 'skipped' if skipped and executed + skipped == collected else 'error'
        report.add(check, status, receipt_violation(item, implementation) if status == 'failed' else None)
        report.workload[check] = volume(item, check)
    # Receipts older than batch_id have none at all. One that only some checks carry was assembled.
    if len(runs) > 1 or len(batched) > 1:
        raise ValueError('서로 다른 실행의 결과가 섞였습니다')
    for origin in ('executed', 'reused'):
        if count(metrics[origin], origin) != origins[origin]:
            raise ValueError(f'{origin}: 요약과 기록한 검사 수가 다릅니다')
    return report


FORMATS = {
    'junit': junit,  # pytest, Surefire, Gradle, Kotest, nextest
    'jest': partial(javascript, statuses=JEST),
    'vitest': partial(javascript, statuses=VITEST),
    'playwright': playwright,
    'go': go,
    'formal': partial(receipt, axis='results'),
    'properties': partial(receipt, axis='properties'),
}


def parse_results(kind, path, root=None):
    """Read one report. `root` is the checkout that ran it, because some reports hold absolute paths.

    `timings` and `violations` are present only when the report holds at least one.
    """
    if kind not in FORMATS:
        raise ValueError(f"지원하지 않는 결과 형식: {kind} (지원: {', '.join(FORMATS)})")
    try:
        report = FORMATS[kind](Path(path), root)
    except (AttributeError, KeyError, TypeError, RecursionError) as error:
        raise ValueError(f'{path}: {kind} 결과의 항목이 없거나 형식이 다릅니다: {error!r}') from error
    except ValueError as error:
        raise ValueError(f'{path}: {error}') from error
    if not report.cases:
        raise ValueError(f'{path}: 판정한 시험이 없습니다')
    result = {'cases': dict(sorted(report.cases.items())), 'workload': dict(sorted(report.workload.items())),
              'reused': report.reused}
    if report.timings:
        result['timings'] = dict(sorted(report.timings.items()))
    if report.violations:
        result['violations'] = {test: portable(violation, root)
                                for test, violation in sorted(report.violations.items())}
    return result
