# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Judge reports shaped like the real output of each tool, including retries and damaged files."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from readers import FORMATS, parse_results


def javascript(*items, name='/work/app/a.test.ts', status='passed', **summary):
    """One file of a Jest or Vitest report. Each item is a title, a status and its retry evidence."""
    rows = [{'ancestorTitles': ['cart'], 'title': title, 'status': state, **extra} for title, state, extra in items]
    states = [row['status'] for row in rows]
    return {'numTotalTests': len(rows), 'numPassedTests': states.count('passed'),
            'numFailedTests': states.count('failed'), 'success': status != 'failed',
            'testResults': [{'name': name, 'status': status, 'assertionResults': rows}], **summary}


def playwright(*tests, **changes):
    """One describe block. Each test is a title, project, outcome, the status of every attempt and the expected one."""
    stats = {name: sum(test[2] == name for test in tests) for name in ('expected', 'unexpected', 'flaky', 'skipped')}
    specs = [{'title': title, 'file': 'pay.spec.ts', 'tests': [{
        'projectName': project, 'status': outcome, 'expectedStatus': expected[0] if expected else 'passed',
        'results': [{'status': status, 'retry': retry} for retry, status in enumerate(attempts)]}]}
        for title, project, outcome, attempts, *expected in tests]
    return {'config': {'shard': None}, 'errors': [], 'stats': stats,
            'suites': [{'title': 'pay.spec.ts', 'specs': [], 'suites': [{'title': 'pay', 'specs': specs}]}], **changes}


def go(*events):
    """Each event is an action, a package and optionally a test and its output."""
    return '\n'.join(json.dumps({key: value for key, value in zip(('Action', 'Package', 'Test', 'Output'), event)
                                 if value is not None}) for event in events)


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
        self.assertEqual(result, {'cases': result['cases'], 'workload': {}, 'reused': False})
        return result['cases']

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
                'shop.Cart.adds': 'passed', 'shop.Cart.price': 'failed', 'shop.Cart.store': 'failed',
                'shop.Cart.later': 'skipped', 'shop.Cart.sync': 'flaky', 'shop.Disabled': 'skipped'})
        # Gradle writes one test case for each attempt.
        self.assertEqual(self.cases('junit', '''<testsuite tests="2" failures="1">
            <testcase classname="A" name="t"><failure/></testcase><testcase classname="A" name="t"/></testsuite>'''),
            {'A.t': 'flaky'})
        self.assertEqual(self.cases('junit', '<testsuites errors="1"><testsuite name="setup" errors="1"><error/>'
                                             '</testsuite></testsuites>'), {'setup': 'failed'})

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
            {'test_a.test_rerun': 'flaky', 'test_a.test_down': 'failed', 'test_a.test_p[1]': 'passed'})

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
                self.assertEqual(self.cases(kind, javascript(status='failed')), {'/work/app/a.test.ts': 'failed'})
        pending = javascript(('later', 'pending', {}))
        self.assertEqual(self.cases('jest', pending), {'/work/app/a.test.ts::cart > later': 'skipped'})
        self.rejected('vitest', unfinished=pending)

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
            'chromium::pay.spec.ts::pay > 완료': 'passed', 'webkit::pay.spec.ts::pay > 완료': 'failed',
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
        cached = self.parse('go', go(*passed[:-1], ('output', 'm/ok', None, 'ok  \tm/ok\t(cached)\n'), passed[-1]))
        self.assertEqual(cached, {'cases': expected, 'workload': {}, 'reused': True})
        # A compile error and os.Exit fail the package without a failed test event.
        broken = go(('build-fail',), ('start', 'm/bad'), ('fail', 'm/bad'),
                    ('start', 'm/exit'), ('run', 'm/exit', 'TestE'), ('fail', 'm/exit'))
        self.assertEqual(self.cases('go', broken), {'m/bad': 'failed', 'm/exit::TestE': 'failed'})
        retry = [('run', 'm', 'TestR'), ('fail', 'm', 'TestR'), ('fail', 'm'),
                 ('start', 'm'), ('run', 'm', 'TestR'), ('pass', 'm', 'TestR'), ('pass', 'm')]
        self.assertEqual(self.cases('go', go(*retry)), {'m::TestR': 'flaky'})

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
                                           'pay/slow': 'skipped'})
        self.assertTrue(result['reused'])
        self.assertEqual(result['workload']['pay/model'],
                         model | {'checked_predicates': ['DepositLast', 'TaxFirst'], 'collected': 1})
        self.assertEqual(result['workload']['pay/proof'], proof | {'collected': 1})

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
