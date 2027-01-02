# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Judge what Hypothesis, fast-check, Playwright and TLC really wrote for a violation, its replay and a run without one.

tests/maintenance/extended-runners holds the cases and their reports. capture.py there runs the tools again. The
reports came from a Windows host, and the tests need none of the tools.
"""

from contextlib import redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '.agents/skills/verification-maintenance/scripts'))
from readers import parse_results


CAPTURES = ROOT / 'tests/maintenance/extended-runners'


def parsed(kind, name):
    return parse_results(kind, CAPTURES / name)


class PropertyRuns(unittest.TestCase):
    def test_receipt_separates_violations_discards_and_runs_without_a_verdict(self):
        result = parsed('properties', 'properties.json')
        self.assertEqual(result['cases'], {
            f'{tool}/{run}': status for tool in ('hypothesis', 'fast-check') for run, status in (
                ('shrinks', 'failed'), ('replays', 'failed'), ('discards', 'passed'), ('exhausts', 'error'))})
        work = result['workload']
        for tool, discarded, exhausted in (('hypothesis', 9, 51), ('fast-check', 10, 5001)):
            with self.subTest(tool):
                # Discarded inputs are counted apart: they neither shrink nor inflate the judged cases.
                self.assertEqual((work[f'{tool}/discards']['cases'], work[f'{tool}/discards']['rejected']),
                                 (50, discarded))
                self.assertEqual((work[f'{tool}/exhausts']['cases'], work[f'{tool}/exhausts']['rejected']),
                                 (0, exhausted))

    def test_receipt_names_one_violation_for_a_counterexample_and_its_replay(self):
        violations = parsed('properties', 'properties.json')['violations']
        negative = 'AssertionError: -1 not greater than or equal to 0 : balance is negative'
        minimal = 'seed=41 path=0:1 minimal=[1,10]'
        self.assertEqual(violations, {'hypothesis/shrinks': negative, 'hypothesis/replays': negative,
                                      'fast-check/shrinks': minimal, 'fast-check/replays': minimal})

    def test_junit_of_hypothesis_names_the_assertion_and_not_the_shrunk_input(self):
        result = parsed('junit', 'hypothesis/report.xml')
        test = 'tests.maintenance.extended-runners.hypothesis.checks.WalletTest.test_{}'.format
        negative = 'AssertionError: -1 not greater than or equal to 0 : balance is negative'
        self.assertEqual(result['violations'], {test('shrinks'): negative, test('replays'): negative})
        self.assertEqual(result['cases'][test('discards')], 'passed')
        # pytest writes the health check of a filtered-out strategy as <failure>.
        self.assertEqual(result['cases'][test('exhausts')], 'error')

    def test_junit_of_fast_check_never_takes_discarded_inputs_for_a_violation(self):
        result = parsed('junit', 'fast-check/report.xml')
        cases, violations = result['cases'], result.get('violations', {})
        self.assertEqual({name: cases[f'test.{name}'] for name in ('shrinks', 'replays', 'discards')},
                         {'shrinks': 'failed', 'replays': 'failed', 'discards': 'passed'})
        self.assertEqual(cases['test.exhausts'], 'error')
        negative = 'AssertionError [ERR_ASSERTION]: balance is negative'
        self.assertEqual(violations, {'test.shrinks': negative, 'test.replays': negative})


class PlaywrightRuns(unittest.TestCase):
    def test_merged_shards_keep_every_outcome_and_attempt(self):
        result = parsed('playwright', 'playwright/merged.json')
        test = 'wallet.spec.mjs::wallet > {}'.format
        self.assertEqual(result['cases'], {test(name): status for name, status in {
            'passes': 'passed', 'recovers on retry': 'flaky', 'known defect': 'expected_failure',
            'fixed defect': 'failed', 'negative balance': 'failed', 'never settles': 'error',
            'not supported': 'skipped'}.items()})
        # A pass that should have failed is a failure, but shows no violated expectation.
        self.assertEqual(result['violations'], {
            test('negative balance'): 'Error: expect(received).toBeGreaterThanOrEqual(expected) '
                                      'Expected: >= 0 Received: -1'})
        self.assertEqual({name: timing['attempts'] for name, timing in result['timings'].items()}, {
            test('passes'): 1, test('recovers on retry'): 2, test('known defect'): 1, test('fixed defect'): 2,
            test('negative balance'): 2, test('never settles'): 2})
        self.assertGreater(result['timings'][test('never settles')]['retry_ms'], 300)

    def test_one_green_shard_is_not_a_result(self):
        with self.assertRaisesRegex(ValueError, 'merge-reports'):
            parsed('playwright', 'playwright/shard-1.json')


class TlcRuns(unittest.TestCase):
    """The log of each run goes through the adapter again, and its verdict must be the one in the receipt."""

    CHECKS = (('AtMostOnce', 'Safety', None, 12), ('Completes', 'Progress', 'Completes', 13))

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('tlc_check', ROOT / 'tests/native/tlc_check.py')
        cls.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.adapter)

    def judge(self, config, temporal, code, output):
        """The adapter's verdict and measurements when TLC ends with this code and output."""
        with tempfile.TemporaryDirectory() as directory:
            jar = Path(directory) / 'tla2tools.jar'
            jar.write_bytes(b'')
            with (mock.patch.dict(os.environ, TLA2TOOLS=str(jar), JAVA=sys.executable),
                  mock.patch.object(self.adapter, 'JAR_SHA256', hashlib.sha256(b'').hexdigest()),
                  mock.patch.object(self.adapter.subprocess, 'run',
                                    return_value=subprocess.CompletedProcess([], code, output.encode())),
                  redirect_stdout(io.StringIO())):
                return self.adapter.check_model(CAPTURES / 'tlc/Charge.tla', CAPTURES / f'tlc/{config}.cfg', {},
                                                temporal)[:2]

    def test_receipt_names_safety_and_progress_violations(self):
        result = parsed('formal', 'formal.json')
        self.assertEqual(result['cases'], {'charge/AtMostOnce': 'failed', 'charge/Completes': 'failed'})
        self.assertEqual(result['violations'], {'charge/AtMostOnce': 'Invariant AtMostOnce is violated.',
                                                'charge/Completes': 'Temporal properties were violated.'})
        self.assertEqual({check: work['states'] for check, work in result['workload'].items()},
                         {'charge/AtMostOnce': 7, 'charge/Completes': 10})

    def test_adapter_keeps_the_whole_trace_of_both_violations(self):
        receipt = json.loads((CAPTURES / 'formal.json').read_text(encoding='utf-8'))['results']
        for name, config, temporal, code in self.CHECKS:
            with self.subTest(name):
                log = (CAPTURES / f'tlc/{name}.log').read_text(encoding='utf-8')
                verdict, workload = self.judge(config, temporal, code, log)
                item = receipt[f'charge/{name}']
                self.assertEqual((verdict, workload),
                                 ({'status': 'failed', 'replay': item['replay']}, item['run']['workload']))
        # A progress violation is a cycle, so its trace is incomplete without the state that it returns to.
        self.assertRegex(verdict['replay'], r'\n6: Back to state: <Charge .*>$')

    def test_adapter_has_no_verdict_for_a_log_that_stops_before_the_violation(self):
        for name, config, temporal, code in self.CHECKS:
            log = (CAPTURES / f'tlc/{name}.log').read_text(encoding='utf-8')
            cut = log[:log.index('violated')]
            for ended in (code, 0, 1):
                with self.subTest(name, code=ended):
                    self.assertEqual(self.judge(config, temporal, ended, cut)[0]['status'], 'not_run')


if __name__ == '__main__':
    unittest.main()
