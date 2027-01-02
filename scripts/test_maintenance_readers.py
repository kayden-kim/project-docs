# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Judge reports shaped like the real output of each tool, including retries and damaged files.

tests/maintenance holds reports that the tools really wrote. captures.json there says how.
"""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from readers import FORMATS, parse_results


CAPTURES = Path(__file__).resolve().parents[1] / 'tests/maintenance'


def javascript(*items, name='/work/app/a.test.ts', status='passed', **summary):
    """One file of a Jest or Vitest report. Each item is a title, a status and its retry evidence."""
    rows = [{'ancestorTitles': ['cart'], 'title': title, 'status': state, **extra} for title, state, extra in items]
    states = [row['status'] for row in rows]
    return {'numTotalTests': len(rows), 'numPassedTests': states.count('passed'),
            'numFailedTests': states.count('failed'), 'success': status != 'failed',
            'testResults': [{'name': name, 'status': status, 'assertionResults': rows}], **summary}


def playwright(*tests, **changes):
    """One describe block. Each test is a title, project, outcome, its attempts and the expected status.

    An attempt is a status, or its whole result.
    """
    stats = {name: sum(test[2] == name for test in tests) for name in ('expected', 'unexpected', 'flaky', 'skipped')}
    specs = [{'title': title, 'file': 'pay.spec.ts', 'tests': [{
        'projectName': project, 'status': outcome, 'expectedStatus': expected[0] if expected else 'passed',
        'results': [{'retry': retry, **(attempt if isinstance(attempt, dict) else {'status': attempt})}
                    for retry, attempt in enumerate(attempts)]}]}
        for title, project, outcome, attempts, *expected in tests]
    return {'config': {'shard': None}, 'errors': [], 'stats': stats,
            'suites': [{'title': 'pay.spec.ts', 'specs': [], 'suites': [{'title': 'pay', 'specs': specs}]}], **changes}


def go(*events):
    """Each event is an action, a package and optionally a test, its output and a dict of other fields."""
    return '\n'.join(json.dumps({key: value for key, value in zip(('Action', 'Package', 'Test', 'Output'), event)
                                 if value is not None and not isinstance(value, dict)}
                                | (event[-1] if isinstance(event[-1], dict) else {})) for event in events)


def receipt(kind, checks):
    """A batch of scripts/formal.py. Each check is its workload and the changes to its record and run."""
    rows, axis = {}, 'results' if kind == 'formal' else 'properties'
    for name, (workload, item, run) in checks.items():
        rows[name] = {'status': 'passed', 'collected': 1, 'executed': 1, 'skipped': 0, 'evidence': '1.log', **item,
                      'run': {'id': 'run-1', 'scope': kind, 'origin': 'executed', 'revision': 'v1',
                              'observed': True, 'duration_ms': 12.5, 'workload': workload, **run}}
    origins = [row['run']['origin'] for row in rows.values()]
    data = {'revision': 'v1', 'inventory_hash': None, 'results': {}, 'properties': {}, axis: rows,
            'metrics': {'executed': origins.count('executed'), 'reused': origins.count('reused'), 'excluded': 0,
                        'target': None}}
    if kind == 'properties':
        data['selection'] = {'mode': 'all', 'groups': ['properties']}
    return data


class ReaderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'report'

    def parse(self, kind, report, root=None):
        self.path.write_text(report if isinstance(report, str) else json.dumps(report), encoding='utf-8')
        return parse_results(kind, self.path, root)

    def cases(self, kind, report):
        result = self.parse(kind, report)
        self.assertEqual((result['workload'], result['reused']), ({}, False))
        return result['cases']

    def judged(self, kind, report, root=None):
        """The verdict and violation of each test."""
        result = self.parse(kind, report, root)
        violations = result.get('violations', {})
        failed = {test for test, status in result['cases'].items() if status == 'failed'}
        self.assertLessEqual(violations.keys(), failed)
        return {test: (status, violations.get(test)) for test, status in result['cases'].items()}

    def junit(self, *failures):
        """One test for each element, named by its position."""
        rows = ''.join(f'<testcase classname="A" name="{index}">{body}</testcase>'
                       for index, body in enumerate(failures))
        found = self.judged('junit', f'<testsuite>{rows}</testsuite>')
        return [found[f'A.{index}'] for index in range(len(failures))]

    def timings(self, kind, report):
        return self.parse(kind, report).get('timings', {})

    def rejected(self, kind, **reports):
        for name, report in reports.items():
            with self.subTest(kind=kind, report=name), self.assertRaises(ValueError):
                self.parse(kind, report)

    def test_every_format_rejects_empty_truncated_and_foreign_reports(self):
        for kind in (*FORMATS, 'unknown'):
            self.rejected(kind, empty='', truncated='{"a": ', object='{}', array='[]', xml='<html/>')

    def test_junit_keeps_failures_skips_and_retries_apart(self):
        # Surefire and nextest record an earlier failure inside the test that passed later.
        self.assertEqual(self.cases('junit', '''<testsuites tests="6" failures="1" errors="1"><testsuite name="s">
            <testcase classname="shop.Cart" name="adds"/>
            <testcase classname="shop.Cart" name="price"><failure/></testcase>
            <testcase classname="shop.Cart" name="store"><error/></testcase>
            <testcase classname="shop.Cart" name="later"><skipped/></testcase>
            <testcase classname="shop.Cart" name="sync"><flakyFailure/></testcase>
            <testcase classname="shop.Disabled" name=""><skipped/></testcase></testsuite></testsuites>'''), {
                'shop.Cart.adds': 'passed', 'shop.Cart.price': 'failed', 'shop.Cart.store': 'error',
                'shop.Cart.later': 'skipped', 'shop.Cart.sync': 'flaky', 'shop.Disabled': 'skipped'})
        # Gradle writes one test case for each attempt.
        self.assertEqual(self.cases('junit', '''<testsuite tests="2" failures="1">
            <testcase classname="A" name="t"><failure/></testcase><testcase classname="A" name="t"/></testsuite>'''),
            {'A.t': 'flaky'})
        self.assertEqual(self.cases('junit', '<testsuites errors="1"><testsuite name="setup" errors="1"><error/>'
                                             '</testsuite></testsuites>'), {'setup': 'error'})

    def test_junit_errors_are_never_violations(self):
        # A failure of the suite itself is no verdict about a test either.
        self.assertEqual(self.judged('junit', '''<testsuites><testsuite name="setup"><failure message="no database"/>
            </testsuite><testsuite name="s"><testcase classname="A" name="t"/></testsuite></testsuites>'''),
            {'A.t': ('passed', None), 'setup': ('error', None)})
        self.assertEqual(self.junit('<error message="AssertionError: 1 != 2"/>',
                                    '<failure message="1 != 2"/><error message="teardown"/>',
                                    '<failure message="1 != 2"/><skipped type="todo"/>'),
                         [('error', None), ('error', None), ('skipped', None)])
        # pytest writes the teardown error of a failed test as a second record. The failure stays proven.
        report = '''<testsuites name="pytest tests"><testsuite name="pytest" errors="1" failures="1" tests="1">
            <testcase classname="a" name="t" time="0.021"><failure message="assert 1 == 3"/></testcase>
            <testcase classname="a" name="t" time="0.030"><error message="failed on teardown"/></testcase>
            </testsuite></testsuites>'''
        self.assertEqual(self.judged('junit', report), {'a.t': ('failed', 'assert 1 == 3')})
        self.assertEqual(self.timings('junit', report), {'a.t': {'duration_ms': 51.0}})
        # A class that failed as a whole has no test that refuted anything.
        self.assertEqual(self.judged('junit', '<testsuite><testcase classname="A" name="">'
                                              '<failure message="x" type="AssertionError"/></testcase></testsuite>'),
                         {'A': ('error', None)})

    def test_junit_violations_are_what_the_report_says(self):
        for failure, violation in (
                ('<failure type="AssertionError" message=" negative balance "/>', 'negative balance'),
                ('<failure type="AssertionError" message="ValueError: must accept x"/>', 'ValueError: must accept x'),
                ('<failure message="AssertionError: price&#10;assert 1 == 2"/>', 'AssertionError: price'),
                ('<failure message="negative balance">java.lang.AssertionError: negative balance\n\tat A.t(A.java:3)'
                 '</failure>', 'negative balance'),
                ('<failure type="org.mockito.exceptions.verification.WantedButNotInvoked" message="pay() not called"/>',
                 'pay() not called'),
                # fast-check hides what the property threw unless it prints it.
                ('<failure type="Error" message="Property failed after 1 tests&#10;Counterexample: [5]&#10;'
                 'Got AssertionError: lost"/>', 'AssertionError: lost'),
                ('<failure type="Error" message="Property failed after 1 tests&#10;Counterexample: [5]"/>', None),
                # Free text may come from any exception, and an exception is no violation whatever it says.
                ('<failure message="negative balance"/>', None),
                ('<failure message="ValueError: x">stack</failure>', None), ('<failure message="TypeError"/>', None),
                ('<failure type="java.lang.RuntimeException" message="java.lang.AssertionError: lost"/>', None),
                ('<failure message="Failed: async def functions are not natively supported."/>', None),
                # A second failure may be the one that an assertion raised. The count of subtests names nothing.
                ('<failure message="ValueError: x"/><failure message="assert 1 == 2"/>', 'assert 1 == 2'),
                ('<failure message="ValueError: x"/><failure message="contains 1 failed subtest"/>', None),
                ('<failure type="AssertionError"/>', None), ('<failure message="Uncaught AssertionError"/>', None),
                ('<failure>\n  java.lang.AssertionError: lost\n\tat shop.Cart.add(Cart.java:3)</failure>',
                 'java.lang.AssertionError: lost'),
                ('<failure>Traceback (most recent call last):\n  File "/w/test_a.py", line 3, in test\n'
                 '    self.assertEqual(1, 2)\nAssertionError: 1 != 2</failure>', 'AssertionError: 1 != 2'),
                # GoogleTest puts the position first, and the values below.
                ('<failure message="/w/cart_test.cc:10&#10;Expected equality of these values:&#10;  total&#10;'
                 '    Which is: 3&#10;  4" type=""/>', 'Expected equality of these values: total Which is: 3 4'),
                # cargo-nextest names only the position in the message.
                ('<failure message="thread \'t\' (71) panicked at src/lib.rs:5:9" '
                 'type="test failure with exit code 101">'
                 "thread 't' (71) panicked at src/lib.rs:5:9:\nassertion `left == right` failed\n  left: 1\n right: 2\n"
                 'note: run with RUST_BACKTRACE=1</failure>', 'assertion `left == right` failed left: 1 right: 2'),
                ('<failure message="assert &lt;Cart object at 0x7f21ab&gt; is None"/>',
                 'assert <Cart object at 0x> is None'),
                # Nothing here says what was violated.
                ('<failure/>', None), ('<failure message=" " type="">\n</failure>', None),
                ('<failure message="Failed" type="">=== RUN TestA</failure>', None),
                ('<failure type="test timeout"/>', None), ('<failure type="test abort (leaked handles)"/>', None),
                ('<failure message="test passed on attempt 2/3" type="flaky failure"/><flakyFailure/>', None),
                ('<failure message="Failed: Timeout (&gt;1.0s) from pytest-timeout."/>', None),
                ('<failure message="[XPASS(strict)] bug 8">[XPASS(strict)] bug 8</failure>', None),
                ('<failure type="test failure with exit code 101"/>', None)):
            with self.subTest(failure):
                self.assertEqual(self.junit(failure), [('failed', violation)])
        long = self.junit(f'<failure message="assert {"x" * 5000}"/>')[0][1]
        self.assertLess(len(long), 1000)
        self.assertNotEqual(long, self.junit(f'<failure message="assert {"x" * 4999}y"/>')[0][1])

    def captured(self, kind, name, *, proven, errors=(), unproven=(), passed=('passes',), skipped=()):
        """Compare every test of a real report. `proven` maps a test to its violation."""
        expected = {test: ('failed', violation) for test, violation in proven.items()}
        for status, tests in (('error', errors), ('failed', unproven), ('passed', passed), ('skipped', skipped)):
            expected.update((test, (status, None)) for test in tests)
        result = parse_results(kind, CAPTURES / name)
        violations = result.get('violations', {})
        with self.subTest(name):
            self.assertEqual({test: (status, violations.get(test)) for test, status in result['cases'].items()},
                             expected)

    def test_real_python_javascript_and_rust_junit_reports(self):
        self.captured(
            'junit', 'pytest/report.xml',
            proven={f'checks.test_{name}': violation for name, violation in {
                'assertion': 'assert (1 + 1) == 3', 'assertion_then_teardown': 'assert (1 + 1) == 3',
                'subtests': 'assert (1 + 1) == 3', 'assertion_with_message': 'AssertionError: total: negative balance',
                'assertion_about_an_error': 'AssertionError: ValueError: must accept x',
                'declared_failure': 'Failed: negative balance', 'missing_exception': 'Failed: DID NOT RAISE ValueError',
                'wrong_exception_message': 'AssertionError: Regex pattern did not match.'}.items()},
            errors=['checks.test_setup', 'checks.test_teardown'],
            unproven=[f'checks.test_{name}' for name in (
                'value_error', 'custom_error', 'error_then_teardown', 'error_while_handling_an_assertion')],
            passed=['checks.test_passes'])
        equal = 'Expected values to be strictly equal: 2 !== 3'
        self.captured(
            'junit', 'node/report.xml',
            proven={'test.assertion': equal, 'test.assertion before teardown': equal,
                    'test.assertion with a message': 'negative balance',
                    'test.assertion about an error': 'TypeError: must accept null',
                    'test.missing exception': 'Missing expected exception.'},
            errors=['test.never runs', 'test.never starts', 'test.passes before teardown', 'test.timeout'],
            unproven=['test.plain error', 'test.type error'],
            passed=['test.passes', 'test.passes before suite teardown'])
        self.captured(
            'junit', 'deno/report.xml',
            proven={f'./checks.test.mjs.{name}': f'Uncaught AssertionError: {text}' for name, text in {
                'assertion': equal, 'assertion with a message': 'negative balance',
                'missing exception': 'Missing expected exception.'}.items()},
            unproven=['./checks.test.mjs.plain error', './checks.test.mjs.type error'],
            passed=['./checks.test.mjs.passes'])
        # Bun calls every failure an AssertionError, also that of a hook.
        self.captured(
            'junit', 'bun/report.xml', proven={},
            unproven=['assertion', 'assertion with a message', 'declared failure', 'missing exception', 'plain error',
                      'type error', 'broken beforeAll.(unnamed)', 'broken beforeEach.never starts',
                      'broken afterEach.passes before teardown', 'broken afterEach.assertion before teardown'])
        # libtest reports the message of assert! like that of any other panic.
        self.captured(
            'junit', 'nextest/report.xml',
            proven={'checks.tests::assertion': 'assertion `left == right` failed left: 2 right: 3',
                    'checks.tests::missing_panic': 'note: test did not panic as expected'},
            unproven=[f'checks.tests::{name}' for name in (
                'assertion_about_an_error', 'assertion_with_message', 'expect_err', 'index', 'overflow', 'unwrap_err',
                'unwrap_none')], passed=['checks.tests::passes'])

    def test_real_vitest_and_jest_reports(self):
        equal = 'expected 2 to be 3 // Object.is equality'
        proven = {'assertion': equal, 'assertion with a message': f'negative balance: {equal}',
                  'broken afterEach > assertion before teardown': equal,
                  'declared failure': 'TypeError: must accept null',
                  'missing exception': "expected function to throw an error, but it didn't"}
        broken = ['type error', 'timeout', 'broken beforeEach > never starts',
                  'broken afterEach > passes before teardown']
        # The XML has a test for the failed suite. The JSON only fails the file, which other failures explain.
        name = 'checks.test.mjs.{}'.format
        self.captured('junit', 'vitest/report.xml', proven={name(test): text for test, text in proven.items()},
                      unproven=map(name, [*broken, 'plain error', 'broken beforeAll']), passed=[name('passes')],
                      skipped=[name('broken beforeAll > never runs')])
        name = '/work/vitest/checks.test.mjs::{}'.format
        self.captured('vitest', 'vitest/report.json',
                      proven={name(test): f'AssertionError: {text}' for test, text in proven.items()},
                      errors=map(name, broken), unproven=[name('plain error')], passed=[name('passes')],
                      skipped=[name('broken beforeAll > never runs')])
        name = '/work/jest/checks.test.js::{}'.format
        equal = 'Error: expect(received).toBe(expected) // Object.is equality Expected: 3 Received: 2'
        self.captured('jest', 'jest/report.json', proven={
            name('assertion'): equal, name('assertion with a message'): equal,
            name('broken afterEach > assertion before teardown'): equal,
            name('missing exception'): 'Error: expect(received).toThrow(expected) Expected constructor: TypeError'},
            errors=map(name, broken), unproven=map(name, ['plain error', 'broken beforeAll > never runs']),
            passed=[name('passes')])

    def test_real_jvm_reports(self):
        equal = 'expected: <3> but was: <2>'
        proven = {'ChecksTest.assertion': equal, 'TeardownTest.assertion': equal,
                  'ChecksTest.assertionWithMessage': 'negative balance',
                  'ChecksTest.missingException': 'Expected java.lang.IllegalArgumentException to be thrown, '
                                                 'but nothing was thrown.',
                  'ChecksTest.wrongException': 'Unexpected exception type thrown, expected: '
                                               '<java.lang.IllegalArgumentException> but was: '
                                               '<java.lang.IllegalMonitorStateException>'}
        # Surefire writes other exceptions as <error>. No report says that a class extends AssertionError.
        self.captured(
            'junit', 'surefire/report.xml', proven={f'example.{test}': text for test, text in proven.items()},
            errors=[f'example.{test}' for test in (
                'ChecksTest.runtimeException', 'ChecksTest.errorCausedByAssertion', 'SetupTest.neverStarts',
                'SuiteSetupTest', 'SuiteTeardownTest', 'TeardownTest.passes')],
            unproven=['example.ChecksTest.customAssertion'],
            passed=['example.ChecksTest.passes', 'example.SuiteTeardownTest.passes'])
        # Gradle writes every exception as <failure>, and marks only the setup and teardown of a class.
        self.captured(
            'junit', 'gradle/reports', proven={
                f'example.{test}()': f'org.opentest4j.AssertionFailedError: {text}' for test, text in proven.items()}
            | {'example.ChecksTest.errorCausedByAssertion()': 'java.lang.AssertionError: negative balance'},
            errors=['example.SuiteSetupTest.initializationError', 'example.SuiteTeardownTest.executionError'],
            unproven=[f'example.{test}()' for test in (
                'ChecksTest.customAssertion', 'ChecksTest.runtimeException', 'SetupTest.neverStarts',
                'TeardownTest.passes')],
            passed=['example.ChecksTest.passes()', 'example.SuiteTeardownTest.passes()'])
        self.captured('junit', 'gradle/junit4.xml', proven={}, errors=['ChecksTest.classMethod'], passed=())

    def test_real_go_report(self):
        self.captured(
            'go', 'go/report.jsonl',
            proven={'checks::TestAssertion': 'got 2 want 3', 'checks::TestTeardownAfterAssertion': 'got 2 want 3',
                    'checks::TestDeclaredViolation': 'items=[1 1]',
                    'checks::TestUnexpectedError': 'ValueError: must accept 1'},
            errors=['checks/panics::TestPanics', 'checks/panics::TestPanics/empty', 'checks/setup'],
            passed=['checks::TestPasses'])

    def test_violations_compare_equal_between_checkouts(self):
        found = []
        for name in ('before', 'after'):
            root = self.path.parent / name
            report = f'''<testsuite><testcase name="t"><failure type="AssertionError"
                message="lost {root / 'data' / 'a.json'}"/></testcase></testsuite>'''
            found.append(self.judged('junit', report, root)['t'])
        self.assertEqual(found[0], found[1])
        self.assertIn('a.json', found[0][1])

    def test_repeated_failures_have_a_violation_only_when_they_agree(self):
        for second, violation in (('assert 1 == 2', 'assert 1 == 2'), ('assert 1 == 3', None), ('ValueError: x', None)):
            with self.subTest(second):
                self.assertEqual(self.judged('junit', f'''<testsuite><testcase name="t">
                    <failure message="assert 1 == 2"/></testcase><testcase name="t"><failure message="{second}"/>
                    </testcase></testsuite>'''),
                    {'t': ('failed', violation)})

    def test_junit_times_cover_the_attempts_that_the_report_shows(self):
        self.assertEqual(self.timings('junit', '''<testsuite>
            <testcase name="once" time="0.5"/><testcase name="grouped" time="1,234.5"/>
            <testcase name="flaky" time="0.2"><flakyFailure time="0.1"/><flakyError time="0.3"/></testcase>
            <testcase name="failing" time="0.1"><failure/><rerunFailure time="0.2"/></testcase>
            <testcase name="untimed" time="0.2"><flakyFailure/></testcase>
            <testcase name="never"/><testcase name="later" time="0"><skipped/></testcase>
            <testcase name="comma" time="0,5"/><testcase name="nan" time="nan"/><testcase name="below" time="-1"/>
            </testsuite>'''), {
                'once': {'duration_ms': 500.0}, 'grouped': {'duration_ms': 1234500.0},
                'flaky': {'duration_ms': 600.0, 'attempts': 3, 'retry_ms': 500.0},
                'failing': {'duration_ms': 300.0, 'attempts': 2, 'retry_ms': 200.0},
                'untimed': {'attempts': 2, 'retry_ms': 200.0}})
        # Each record of pytest-rerunfailures is one attempt.
        self.assertEqual(self.timings('junit', '''<testsuites name="pytest tests"><testsuite name="pytest">
            <testcase name="rerun" time="0.1"/><testcase name="rerun" time="0.2"/>
            <testcase name="lost" time="0.1"/><testcase name="lost" time="0.3"><failure message="assert 0"/></testcase>
            </testsuite></testsuites>'''), {
                'rerun': {'duration_ms': 300.0, 'attempts': 2, 'retry_ms': 200.0},
                'lost': {'duration_ms': 400.0, 'attempts': 2, 'retry_ms': 300.0}})

    def test_junit_expected_failures_and_disabled_tests_are_not_passes(self):
        # pytest counts an xfail as skipped, and reports a strict unexpected pass as a failure.
        self.assertEqual(self.cases('junit', '''<testsuites name="pytest tests">
            <testsuite name="pytest" errors="0" failures="1" skipped="1" tests="3">
            <testcase classname="test_a" name="test_known"><skipped type="pytest.xfail" message="bug 7"/></testcase>
            <testcase classname="test_a" name="test_fixed"><failure message="[XPASS(strict)] bug 8"/></testcase>
            <testcase classname="test_a" name="test_ok"/></testsuite></testsuites>'''), {
                'test_a.test_known': 'expected_failure', 'test_a.test_fixed': 'failed', 'test_a.test_ok': 'passed'})
        self.assertEqual(self.cases('junit', '''<testsuite tests="2" skipped="2">
            <testcase classname="A" name="known"><skipped type="XFAIL" message="expected failure: 1"/></testcase>
            <testcase classname="A" name="later"><skipped type="pytest.skip" message="xfail"/></testcase>
            </testsuite>'''), {'A.known': 'expected_failure', 'A.later': 'skipped'})
        # GoogleTest and CTest write a disabled test without any child element.
        self.assertEqual(self.cases('junit', '''<testsuite tests="3" disabled="2" skipped="0">
            <testcase classname="A" name="runs" status="run" result="completed"/>
            <testcase classname="A" name="DISABLED_t" status="notrun" result="suppressed"/>
            <testcase classname="A" name="off" status="disabled"/></testsuite>'''), {
                'A.runs': 'passed', 'A.DISABLED_t': 'skipped', 'A.off': 'skipped'})

    def test_pytest_reruns_are_visible_although_the_report_hides_their_failure(self):
        # Subtests also count in `tests`, so it can exceed the recorded cases.
        self.assertEqual(self.cases('junit', '''<testsuites name="pytest tests">
            <testsuite name="pytest" errors="1" failures="0" skipped="0" tests="9">
            <testcase classname="test_a" name="test_rerun"/><testcase classname="test_a" name="test_rerun"/>
            <testcase classname="test_a" name="test_down"/>
            <testcase classname="test_a" name="test_down"><error/></testcase>
            <testcase classname="test_a" name="test_p[1]"/></testsuite></testsuites>'''),
            {'test_a.test_rerun': 'flaky', 'test_a.test_down': 'error', 'test_a.test_p[1]': 'passed'})

    def test_junit_rejects_partial_and_ambiguous_reports(self):
        case = '<testcase classname="A" name="t"/>'
        self.rejected('junit', fewer=f'<testsuite tests="2">{case}</testsuite>',
                      more=f'<testsuite tests="0">{case}</testsuite>',
                      hidden_failure=f'<testsuite tests="1" failures="1">{case}</testsuite>',
                      hidden_skip=f'<testsuite tests="1" skipped="1">{case}</testsuite>',
                      duplicate=f'<testsuite>{case}{case}</testsuite>',
                      nameless='<testsuite><testcase classname="A"/></testsuite>',
                      none='<testsuite tests="0"/>', truncated=f'<testsuite>{case}')

    def test_junit_directory_needs_every_class_report_to_be_readable(self):
        self.path.mkdir()
        for name in ('B', 'A'):
            (self.path / f'TEST-{name}.xml').write_text(
                f'<testsuite tests="1"><testcase classname="{name}" name="t"/></testsuite>', encoding='utf-8')
        self.assertEqual(list(parse_results('junit', self.path)['cases']), ['A.t', 'B.t'])
        (self.path / 'TEST-C.xml').write_text('<testsuite>', encoding='utf-8')
        with self.assertRaises(ValueError):
            parse_results('junit', self.path)

    def test_jest_and_vitest_expose_retries_in_their_own_fields(self):
        plain = [('adds', 'passed', {'invocations': 1, 'failureMessages': []}), ('later', 'todo', {})]
        for kind, retried in (('jest', {'invocations': 2, 'retryReasons': ['first']}),
                              ('vitest', {'failureMessages': ['Error: first']})):
            with self.subTest(kind=kind):
                self.assertEqual(self.cases(kind, javascript(*plain, ('sync', 'passed', retried))), {
                    '/work/app/a.test.ts::cart > adds': 'passed', '/work/app/a.test.ts::cart > later': 'skipped',
                    '/work/app/a.test.ts::cart > sync': 'flaky'})
                failed = javascript(('price', 'failed', {}), status='failed')
                self.assertEqual(self.cases(kind, failed), {'/work/app/a.test.ts::cart > price': 'failed'})
                # A file that cannot load has no failed assertion to report.
                self.assertEqual(self.cases(kind, javascript(status='failed')), {'/work/app/a.test.ts': 'error'})
                # A hook that failed after its tests passed is not one of them.
                self.assertEqual(self.cases(kind, javascript(('adds', 'passed', {}), status='failed', success=False)), {
                    '/work/app/a.test.ts::cart > adds': 'passed', '/work/app/a.test.ts': 'error'})
        pending = javascript(('later', 'pending', {}))
        self.assertEqual(self.cases('jest', pending), {'/work/app/a.test.ts::cart > later': 'skipped'})
        self.rejected('vitest', unfinished=pending)

    def test_jest_and_vitest_failures_are_violations_only_when_an_assertion_raised_them(self):
        stack = '\n    at Object.toBe (/work/app/a.test.ts:4:25)\n    at new Promise (<anonymous>)'
        equal = 'Error: expect(received).toBe(expected) // Object.is equality'
        hidden = 'Error: Property failed after 1 tests\n{ seed: 3, path: "0:1:0", endOnFailure: true }\n' \
                 'Counterexample: [5]\nShrunk 2 time(s)'
        for messages, expected in (
                ([f'{equal}\n\nExpected: 2\nReceived: 1{stack}'], ('failed', f'{equal} Expected: 2 Received: 1')),
                (['\x1b[31mAssertionError: expected 1 to be 2 // Object.is equality\x1b[39m' + stack],
                 ('failed', 'AssertionError: expected 1 to be 2 // Object.is equality')),
                (['assert.strictEqual(received, expected)\n\nExpected value to strictly be equal to:\n  2\n'
                  'Received:\n  1' + stack], ('failed', 'assert.strictEqual(received, expected) '
                                       'Expected value to strictly be equal to: 2 Received: 1')),
                # The proven violation stays when a hook breaks afterwards.
                (['TypeError: client is undefined' + stack, 'AssertionError: lost' + stack],
                 ('failed', 'AssertionError: lost')),
                ([hidden + '\nGot AssertionError: expected false to be true' + stack],
                 ('failed', 'AssertionError: expected false to be true')),
                ([hidden + '\nGot error: Property failed by returning false'],
                 ('failed', 'error: Property failed by returning false')),
                # The report does not say whether an assertion raised these.
                ([hidden + '\n\nHint: Increase the verbosity level' + stack], ('failed', None)),
                (['Error: broken rule' + stack], ('failed', None)), ([], ('failed', None)), ([''], ('failed', None)),
                (['Error: broken rule', 'TypeError: client is undefined'], ('failed', None)),
                ([f'{equal}\n\nMatcher error: received value must be a number' + stack], ('failed', None)),
                # Each of these broke before a verdict.
                (["TypeError: Cannot read properties of null (reading 'x')" + stack], ('error', None)),
                (['TypeError: expect(...).toBeBig is not a function' + stack], ('error', None)),
                (['Error: thrown: "Exceeded timeout of 50 ms for a test.\nAdd a timeout value"' + stack],
                 ('error', None)),
                (['TestTimeoutError: Test timed out in 50ms.\nIf this is a long test' + stack], ('error', None)),
                (['Error: Hook timed out in 10000ms.' + stack], ('error', None)),
                ([hidden + '\nGot TypeError: null has no x'], ('error', None))):
            for kind in ('jest', 'vitest'):
                with self.subTest(kind=kind, messages=messages):
                    report = javascript(('t', 'failed', {'failureMessages': messages}), status='failed')
                    self.assertEqual(self.judged(kind, report), {'/work/app/a.test.ts::cart > t': expected})
        unexpected = javascript(('t', 'failed', {'failing': True, 'failureMessages': [
            'Error: Failing test passed even though it was supposed to fail.' + stack]}), status='failed')
        self.assertEqual(self.judged('jest', unexpected), {'/work/app/a.test.ts::cart > t': ('failed', None)})

    def test_jest_times_the_last_attempt_and_vitest_all_of_them(self):
        report = javascript(('once', 'passed', {'invocations': 1, 'duration': 5}),
                            ('twice', 'passed', {'invocations': 2, 'duration': 106}),
                            ('thrice', 'failed', {'invocations': 3, 'duration': 1}),
                            ('later', 'pending', {'invocations': 1, 'duration': None}), status='failed')
        self.assertEqual(self.timings('jest', report), {
            '/work/app/a.test.ts::cart > once': {'duration_ms': 5, 'attempts': 1, 'retry_ms': 0},
            '/work/app/a.test.ts::cart > twice': {'attempts': 2, 'retry_ms': 106},
            '/work/app/a.test.ts::cart > thrice': {'attempts': 3}})
        report = javascript(('sync', 'passed', {'duration': 214.5, 'failureMessages': ['AssertionError: first']}),
                            ('unmeasured', 'passed', {}), ('later', 'skipped', {'duration': 0}))
        self.assertEqual(self.timings('vitest', report), {'/work/app/a.test.ts::cart > sync': {'duration_ms': 214.5}})

    def test_jest_failing_tests_are_expected_failures(self):
        # Jest counts a `test.failing` that failed as passed, and one that passed as failed.
        self.assertEqual(self.cases('jest', javascript(
            ('known', 'passed', {'failing': True, 'invocations': 1}), ('adds', 'passed', {'failing': False}),
            ('sync', 'passed', {'failing': True, 'invocations': 2, 'retryReasons': ['passed first']}))), {
                '/work/app/a.test.ts::cart > known': 'expected_failure', '/work/app/a.test.ts::cart > adds': 'passed',
                '/work/app/a.test.ts::cart > sync': 'flaky'})
        fixed = javascript(('known', 'failed', {'failing': True}), status='failed')
        self.assertEqual(self.cases('jest', fixed), {'/work/app/a.test.ts::cart > known': 'failed'})

    def test_jest_and_vitest_reject_contradictions(self):
        one = ('adds', 'passed', {})
        for kind in ('jest', 'vitest'):
            self.rejected(kind, missing=javascript(one, numTotalTests=2), duplicate=javascript(one, one),
                          unsuccessful=javascript(one, success=False), interrupted=javascript(one, wasInterrupted=True),
                          no_tests=javascript(), unknown=javascript(('adds', 'running', {})))

    def test_file_paths_compare_equal_between_checkouts(self):
        root = self.path.parent / 'before'
        report = javascript(('adds', 'passed', {}), name=str(root / 'src' / 'a.test.ts'))
        self.assertEqual(self.parse('vitest', report, root)['cases'], {'src/a.test.ts::cart > adds': 'passed'})
        with self.assertRaises(ValueError):
            self.parse('vitest', report, self.path.parent / 'after')
        windows = javascript(('adds', 'passed', {}), name='C:\\app\\a.test.ts')
        self.assertEqual(self.cases('jest', windows), {'C:/app/a.test.ts::cart > adds': 'passed'})

    def test_playwright_separates_projects_and_attempts(self):
        report = playwright(('완료', 'chromium', 'expected', ['passed']), ('완료', 'webkit', 'unexpected', ['timedOut']),
                            ('복구', 'chromium', 'flaky', ['failed', 'passed']), ('보류', 'chromium', 'skipped', []),
                            ('순서', 'chromium', 'expected', ['passed', 'passed']))
        self.assertEqual(self.cases('playwright', report), {
            'chromium::pay.spec.ts::pay > 완료': 'passed', 'webkit::pay.spec.ts::pay > 완료': 'error',
            'chromium::pay.spec.ts::pay > 복구': 'flaky', 'chromium::pay.spec.ts::pay > 보류': 'skipped',
            'chromium::pay.spec.ts::pay > 순서': 'flaky'})

    def test_playwright_expected_failures_are_not_passes(self):
        report = playwright(('알려진 결함', '', 'expected', ['failed'], 'failed'),
                            ('고친 결함', '', 'unexpected', ['passed'], 'failed'),
                            ('재시도', '', 'flaky', ['passed', 'failed'], 'failed'),
                            ('보류', '', 'skipped', ['skipped'], 'skipped'))
        self.assertEqual(self.cases('playwright', report), {
            'pay.spec.ts::pay > 알려진 결함': 'expected_failure', 'pay.spec.ts::pay > 고친 결함': 'failed',
            'pay.spec.ts::pay > 재시도': 'flaky', 'pay.spec.ts::pay > 보류': 'skipped'})
        self.rejected('playwright', unexpected_pass=playwright(('완료', '', 'expected', ['passed'], 'failed')),
                      skipped=playwright(('완료', '', 'expected', ['skipped'], 'skipped')),
                      timed_out=playwright(('완료', '', 'expected', ['timedOut'], 'timedOut')))

    def test_playwright_judges_each_attempt_by_its_own_errors(self):
        def failed(*messages):
            return {'status': 'failed', 'errors': [{'message': message} for message in messages]}

        source = '\n\n  2 | let n;\n> 3 | expect(1).toBe(2)\n    |           ^'
        equal = '\x1b[2mexpect(\x1b[22mreceived).toBe(expected) // Object.is equality\n\n' \
                'Expected: \x1b[32m2\x1b[39m\nReceived: 1' + source
        value = 'expect(received).toBe(expected) // Object.is equality Expected: 2 Received: 1'
        located = "Error: expect(locator).toHaveText(expected) failed\n\nLocator: getByText('합계')\n" \
                  'Expected: "3"\nReceived: "4"\nTimeout: 5000ms\n\nCall log:\n  - 9 × locator resolved to <b>4</b>'
        crash = 'Error: worker process exited unexpectedly (code=3, signal=null)'
        for attempts, expected in (
                ([failed('Error: ' + equal)], ('failed', 'Error: ' + value)),
                ([failed(located)], ('failed', "Error: expect(locator).toHaveText(expected) failed Locator: "
                                               "getByText('합계') Expected: \"3\" Received: \"4\"")),
                ([{'status': 'failed', 'error': {'message': 'Error: ' + equal}}], ('failed', 'Error: ' + value)),
                # A violation that one attempt proved stays proven when the next one breaks.
                ([failed('Error: ' + equal), {'status': 'timedOut'}], ('failed', 'Error: ' + value)),
                ([failed('Error: ' + equal), failed(located)], ('failed', None)),
                ([failed('Error: ' + equal), failed('Error: broken rule')], ('failed', None)),
                ([failed('Error: locator.click: Target closed' + source)], ('failed', None)),
                (['failed'], ('failed', None)),
                ([failed("TypeError: Cannot read properties of null (reading 'x')" + source)], ('error', None)),
                ([failed("Error: browserType.launch: Executable doesn't exist at /b/chrome")], ('error', None)),
                ([failed('Error: page.goto: net::ERR_CONNECTION_REFUSED at http://localhost/')], ('error', None)),
                ([failed(crash), failed(crash)], ('error', None)), ([], ('error', None)),
                # An assertion that was still waiting when the test ran out of time has no verdict.
                ([{'status': 'timedOut', 'errors': [{'message': 'Test timeout of 80ms exceeded.'},
                                                    {'message': 'Error: ' + equal}]}], ('error', None))):
            with self.subTest(attempts=attempts):
                report = playwright(('완료', '', 'unexpected', attempts))
                self.assertEqual(self.judged('playwright', report), {'pay.spec.ts::pay > 완료': expected})

    def test_playwright_times_every_attempt(self):
        report = playwright(('완료', '', 'expected', [{'status': 'passed', 'duration': 40}]),
                            ('복구', '', 'flaky', [{'status': 'failed', 'duration': 61},
                                                 {'status': 'failed', 'duration': 50},
                                                 {'status': 'passed', 'duration': 57}]),
                            ('일부', '', 'flaky', ['failed', {'status': 'passed', 'duration': 57}]),
                            ('보류', '', 'skipped', [{'status': 'skipped', 'duration': 0}]))
        self.assertEqual(self.timings('playwright', report), {
            'pay.spec.ts::pay > 완료': {'duration_ms': 40, 'attempts': 1, 'retry_ms': 0},
            'pay.spec.ts::pay > 복구': {'duration_ms': 168, 'attempts': 3, 'retry_ms': 107},
            'pay.spec.ts::pay > 일부': {'attempts': 2, 'retry_ms': 57}})

    def test_playwright_rejects_partial_runs_and_unsupported_passes(self):
        one = ('완료', 'chromium', 'expected', ['passed'])
        self.rejected('playwright', setup_error=playwright(one, errors=[{'message': 'stopped early'}]),
                      shard=playwright(one, config={'shard': {'current': 1, 'total': 2}}),
                      miscounted=playwright(one, stats={'expected': 2, 'unexpected': 0, 'flaky': 0, 'skipped': 0}),
                      repeated=playwright(one, one), no_attempt=playwright(('완료', '', 'expected', [])),
                      wrong_attempt=playwright(('완료', '', 'expected', ['failed'])),
                      interrupted=playwright(('완료', '', 'skipped', ['interrupted'])))

    def test_go_reports_tests_packages_and_cached_results(self):
        passed = [('start', 'm/ok'), ('run', 'm/ok', 'TestA'), ('run', 'm/ok', 'TestA/x'), ('pass', 'm/ok', 'TestA/x'),
                  ('pass', 'm/ok', 'TestA'), ('run', 'm/ok', 'TestS'), ('skip', 'm/ok', 'TestS'), ('pass', 'm/ok')]
        expected = {'m/ok::TestA': 'passed', 'm/ok::TestA/x': 'passed', 'm/ok::TestS': 'skipped'}
        self.assertEqual(self.cases('go', go(*passed, ('start', 'm/none'), ('skip', 'm/none'))), expected)
        # The time of a cached test belongs to the earlier run.
        cached = self.parse('go', go(*passed[:-4], ('pass', 'm/ok', 'TestA', {'Elapsed': 3}), *passed[-3:-1],
                                     ('output', 'm/ok', None, 'ok  \tm/ok\t(cached)\n'), passed[-1]))
        self.assertEqual(cached, {'cases': expected, 'workload': {}, 'reused': True})
        # A compile error and os.Exit fail the package without a failed test event.
        broken = go(('build-fail',), ('start', 'm/bad'), ('fail', 'm/bad'),
                    ('start', 'm/exit'), ('run', 'm/exit', 'TestE'), ('fail', 'm/exit'))
        self.assertEqual(self.cases('go', broken), {'m/bad': 'error', 'm/exit::TestE': 'error'})
        retry = [('run', 'm', 'TestR'), ('fail', 'm', 'TestR'), ('fail', 'm'),
                 ('start', 'm'), ('run', 'm', 'TestR'), ('pass', 'm', 'TestR'), ('pass', 'm')]
        self.assertEqual(self.cases('go', go(*retry)), {'m::TestR': 'flaky'})
        timed = [(*event, {'Elapsed': 0.25}) if event[0] in ('pass', 'fail') else event for event in retry]
        self.assertEqual(self.timings('go', go(*timed)),
                         {'m::TestR': {'duration_ms': 500.0, 'attempts': 2, 'retry_ms': 250.0}})

    def go_judged(self, *events, verdict='fail'):
        """Judge the events of TestA, which ends with this verdict."""
        report = go(('run', 'm', 'TestA'), *events, (verdict, 'm', 'TestA'), (verdict, 'm'))
        return self.judged('go', report)

    def test_go_violations_are_declared_or_marked_by_the_runner(self):
        def line(text, kind=None):
            return 'output', 'm', 'TestA', text, {'OutputType': kind} if kind else {}

        attribute = ('attr', 'm', 'TestA', {'Key': 'formal.violation', 'Value': 'keys=[0 0]'})
        error = line('    a_test.go:3: got 1 want 2\n', 'error')
        for events, violation in (
                # The position may move, and a log line is no error.
                ([line('    a_test.go:2: note\n'), error, line('    a_test.go:9: second\n', 'error')], 'got 1 want 2'),
                ([attribute, error], 'keys=[0 0]'),
                # testify starts with an empty line and the trace.
                ([line('    a_test.go:4: \n', 'error'), *(line(f'        \t{text}\n', 'error-continue') for text in (
                    'Error Trace:\t/w/a_test.go:4', '            \t/w/b_test.go:8', 'Error:      \tNot equal: ',
                    '            \texpected: 1', '            \tactual  : 2'))],
                 'Error: Not equal: expected: 1 actual : 2'),
                # Before Go 1.27 an error looks like a log line. t.Fail says nothing in any version.
                ([line('    a_test.go:3: got 1 want 2\n')], None), ([], None)):
            with self.subTest(events):
                self.assertEqual(self.go_judged(*events), {'m::TestA': ('failed', violation)})
        for verdict in ('pass', 'skip'):
            with self.assertRaises(ValueError):
                self.go_judged(attribute, verdict=verdict)

    def test_go_panics_are_errors_even_when_a_subtest_reports_them(self):
        panic = [('output', 'm', 'TestA', 'panic: nil map [recovered, repanicked]\n'), ('output', 'm', 'TestA', '\n'),
                 ('output', 'm', 'TestA', 'goroutine 9 [running]:\n')]
        subtest = [('run', 'm', 'TestA/in'), ('fail', 'm', 'TestA/in')]
        error = ('output', 'm', 'TestA', '    a_test.go:3: lost\n', {'OutputType': 'error'})
        self.assertEqual(self.go_judged(*panic), {'m::TestA': ('error', None)})
        self.assertEqual(self.go_judged(*subtest, *panic),
                         {'m::TestA': ('error', None), 'm::TestA/in': ('error', None)})
        # A violation reported before the panic stays proven, and printing the word is no panic.
        self.assertEqual(self.go_judged(error, *panic), {'m::TestA': ('failed', 'lost')})
        self.assertEqual(self.go_judged(panic[0]), {'m::TestA': ('failed', None)})

    def test_go_parents_repeat_the_verdict_of_their_subtests(self):
        def subtest(name, *events):
            return [('run', 'm', name), *((action, 'm', name, *rest) for action, *rest in events), ('fail', 'm', name)]

        error = ('output', '    a_test.go:3: lost\n', {'OutputType': 'error'})
        panic = [('output', 'panic: nil map\n'), ('output', 'goroutine 9 [running]:\n')]
        self.assertEqual(self.go_judged(*subtest('TestA/x/y', error), *subtest('TestA/x')), {
            'm::TestA': ('failed', None), 'm::TestA/x': ('failed', None), 'm::TestA/x/y': ('failed', 'lost')})
        self.assertEqual(self.go_judged(*subtest('TestA/x/y', *panic), *subtest('TestA/x')), {
            'm::TestA': ('error', None), 'm::TestA/x': ('error', None), 'm::TestA/x/y': ('error', None)})
        self.assertEqual(self.go_judged(*subtest('TestA/x', *panic), *subtest('TestA/y', error))['m::TestA'],
                         ('failed', None))

    def test_go_rejects_unfinished_and_repeated_runs(self):
        run, done, package = ('run', 'm', 'TestA'), ('pass', 'm', 'TestA'), ('pass', 'm')
        self.rejected('go', package=go(run, done), test=go(run, package), no_start=go(done, package),
                      repeated=go(run, done, run, done, package), build=go(('build-fail',), run, done, package),
                      text=go(run, done, package) + '\nexit status 1', no_tests=go(('start', 'm'), ('skip', 'm')))

    def test_receipts_keep_the_volume_but_not_the_time(self):
        generated = {'cases': 90, 'rejected': 0, 'judge_ns': 17, 'setup_ns': 0, 'generation_ns': 3,
                     'class_hits': {'retry': 30}, 'test_cases': {'a b': 30, 'a': 60},
                     'children': [{'kind': 'test', 'id': 'z', 'duration_ns': 5, 'count': 2},
                                  {'kind': 'build', 'id': 'y', 'duration_ns': 9}]}
        two = {'collected': 2, 'executed': 2, 'test_ids': ['a', 'a b']}
        batch = receipt('properties', {'orders/input': (generated, two, {})})
        result = self.parse('properties', batch)
        self.assertEqual(result['cases'], {'orders/input': 'passed'})
        self.assertFalse(result['reused'])
        work = result['workload']['orders/input']
        self.assertEqual(work.keys(), {'cases', 'rejected', 'class_hits', 'test_cases', 'children', 'collected',
                                       'test_ids'})
        self.assertEqual((work['cases'], work['class_hits'], work['test_cases']),
                         (90, {'retry': 30}, {'a': 60, 'a b': 30}))
        self.assertCountEqual(work['children'], [{'kind': 'test', 'id': 'z', 'count': 2}, {'kind': 'build', 'id': 'y'}])
        # Another order and other durations of the same work compare equal.
        children = [dict(child, duration_ns=1) for child in reversed(generated['children'])]
        generated.update(judge_ns=99, children=children)
        two['test_ids'].reverse()
        again = receipt('properties', {'orders/input': (generated, two, {})})
        self.assertEqual(self.parse('properties', again), result)

    def test_design_receipts_separate_reuse_proofs_and_missing_verdicts(self):
        model = {'states': 2034, 'depth': 21, 'checked_predicates': ['TaxFirst', 'DepositLast'], 'bounds': 'N = 3'}
        proof = {'proofs': 1, 'checked_predicates': ['Sum']}
        result = self.parse('formal', receipt('formal', {
            'pay/model': (model, {}, {'origin': 'reused', 'id': 'earlier'}), 'pay/proof': (proof, {}, {}),
            'pay/slow': ({}, {'status': 'not_run', 'collected': 0, 'executed': 0}, {}),
            'pay/order': ({'states': 7}, {'status': 'failed'}, {})}))
        self.assertEqual(result['cases'], {'pay/model': 'passed', 'pay/order': 'failed', 'pay/proof': 'passed',
                                           'pay/slow': 'error'})
        self.assertTrue(result['reused'])
        self.assertEqual(result['workload']['pay/model'],
                         model | {'checked_predicates': ['DepositLast', 'TaxFirst'], 'collected': 1})
        self.assertEqual(result['workload']['pay/proof'], proof | {'collected': 1})

    def test_receipts_call_only_marked_tests_skipped(self):
        for collected, executed, skipped, status in ((2, 1, 1, 'skipped'), (1, 0, 1, 'skipped'), (3, 1, 1, 'error'),
                                                     (2, 2, 0, 'error'), (0, 0, 0, 'error')):
            counts = {'status': 'not_run', 'collected': collected, 'executed': executed, 'skipped': skipped}
            for kind in ('formal', 'properties'):
                with self.subTest(kind=kind, **counts):
                    self.assertEqual(self.cases_of(kind, counts), {'a': (status, None)})

    def cases_of(self, kind, item):
        return self.judged(kind, receipt(kind, {'a': ({}, item, {})}))

    def test_receipts_name_the_violation_but_not_the_replay_command(self):
        trace = 'Invariant NoDoubleRefund is violated.\nState 1: <Initial predicate>\n/\\ seen = {}'
        for item, design, implementation in (
                ({'replay': trace}, 'Invariant NoDoubleRefund is violated.', 'Invariant NoDoubleRefund is violated.'),
                ({'replay': 'go test ./...\nm::TestA: keys=[0 0]\nm::TestB: x'}, None, 'm::TestA: keys=[0 0]'),
                ({'violation': 'negative balance\nat /w/a.py:3', 'replay': trace},
                 'negative balance', 'negative balance'),
                ({'replay': 'go test ./...'}, None, None), ({'reason': '테스트 1개 실패'}, None, None), ({}, None, None)):
            for kind, violation in (('formal', design), ('properties', implementation)):
                with self.subTest(kind=kind, item=item):
                    self.assertEqual(self.cases_of(kind, item | {'status': 'failed'}), {'a': ('failed', violation)})
        self.rejected('formal', number=receipt('formal', {'a': ({}, {'status': 'failed', 'violation': 3}, {})}))

    def test_receipts_need_a_whole_run_and_a_consistent_origin(self):
        one = {'cases': 3}
        for kind in ('formal', 'properties'):
            # A tool that cannot list all of its inputs still gives a fresh verdict.
            fresh = self.parse(kind, receipt(kind, {'a': (one, {}, {'observed': False})}))
            self.assertEqual((fresh['cases'], fresh['reused']), ({'a': 'passed'}, False))
            target = receipt(kind, {'a': (one, {}, {})})
            target['metrics']['target'] = 'pay'
            unknown = receipt(kind, {'a': (one, {}, {})})
            del unknown['properties' if kind == 'properties' else 'results']['a']['run']['observed']
            self.rejected(kind, target=target, unknown_inputs=unknown,
                          unobserved_reuse=receipt(kind, {'a': (one, {}, {'origin': 'reused', 'observed': False})}),
                          executed_elsewhere=receipt(kind, {'a': (one, {}, {'source_revision': 'v0'})}),
                          other_batch=receipt(kind, {'a': (one, {}, {'batch_id': 'run-0'})}))
        moved = {'origin': 'reused', 'id': 'earlier', 'source_revision': 'v0'}
        self.assertTrue(self.parse('formal', receipt('formal', {'a': (one, {}, moved)}))['reused'])
        self.rejected('formal', same_version=receipt('formal', {'a': (one, {}, moved | {'source_revision': 'v1'})}),
                      batch=receipt('formal', {'a': (one, {}, {'batch_id': 'run-1'})}))
        batch = receipt('properties', {'a': (one, {}, {'batch_id': 'run-1'})})
        self.assertEqual(self.parse('properties', batch)['cases'], {'a': 'passed'})
        self.rejected('properties', reused=receipt('properties', {'a': (one, {}, {'origin': 'reused'})}))
        for mode in ('changed', 'subsystem', 'no_changes'):
            batch['selection']['mode'] = mode
            self.rejected('properties', **{mode: batch})

    def test_receipts_reject_partial_mixed_and_unsupported_passes(self):
        for kind, other in (('formal', 'properties'), ('properties', 'formal')):
            good = receipt(kind, {'a': ({'cases': 3}, {}, {}), 'b': ({'cases': 2}, {}, {})})
            self.assertEqual(self.parse(kind, good)['cases'], {'a': 'passed', 'b': 'passed'})
            axis = 'results' if kind == 'formal' else 'properties'
            bad = {'other_kind': receipt(other, {'a': ({'cases': 3}, {}, {})})}
            for name, where, change in (
                    ('excluded', ('metrics',), {'excluded': 1}), ('missing', ('metrics',), {'executed': 3}),
                    ('previous', (axis, 'a', 'run'), {'origin': 'previous'}),
                    ('mixed', (axis, 'a', 'run'), {'id': 'run-2'}), ('version', (axis, 'a', 'run'), {'revision': 'v0'}),
                    ('scope', (axis, 'a', 'run'), {'scope': other}), ('status', (axis, 'a'), {'status': 'ok'}),
                    ('unexecuted', (axis, 'a'), {'collected': 2}),
                    ('empty', (axis, 'a', 'run', 'workload'), {'cases': 0}),
                    ('negative', (axis, 'a', 'run', 'workload'), {'cases': -1}),
                    ('tests', (axis, 'a', 'run', 'workload'), {'test_cases': {'t': 1}})):
                bad[name] = target = copy.deepcopy(good)
                for key in where:
                    target = target[key]
                target.update(change)
            self.rejected(kind, **bad)
            text = json.dumps(good)
            self.rejected(kind, duplicate_key=text.replace('"b": {', '"a": {', 1))


if __name__ == '__main__':
    unittest.main()
