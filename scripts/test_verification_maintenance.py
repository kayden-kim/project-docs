# /// script
# requires-python = ">=3.11"
# ///
"""Exercise the installed skill's comparison CLI in an isolated product directory."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest


REPORT = Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts/report.py'


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / 'comparison.md'
        self.data = dict(scope='Checkout', goal='speed', change='Reuse browser', decision='keep',
                         reason='Same profile isolation', reductions={})
        for side, times in [('before', [120, 100, 110]), ('after', [60, 55, 50])]:
            path = self.root / f'{side}.log'
            path.write_text(f'price: pass; recovery: pass; elapsed ms: {times}', encoding='utf-8')
            self.data[side] = dict(base='checkout-v1', revision=side, evidence=path.name, command='just test-checkout',
                                   conditions='Chromium, warm', wall_ms=times, passed=2, failed=0, skipped=0,
                                   coverage={'discount': 'unit: price', 'recovery': 'E2E: persisted'})

    def run_report(self, expected, *options, separate_process=False):
        (self.root / 'comparison.json').write_text(json.dumps(self.data), encoding='utf-8')
        args = [str(REPORT), str(self.root), *options]
        if separate_process:
            result = subprocess.run([sys.executable, '-B', *args], cwd=self.root, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
            return

        # Exercise the same CLI and exit path without starting Python for every input variant.
        original = sys.argv
        output = io.StringIO()
        try:
            sys.argv = args
            with redirect_stdout(output), redirect_stderr(output), self.assertRaises(SystemExit) as exit_status:
                runpy.run_path(str(REPORT), run_name='__main__')
        finally:
            sys.argv = original
        self.assertEqual(exit_status.exception.code, expected, output.getvalue())

    def test_comparison_requires_report_and_detects_later_log_changes(self):
        self.run_report(2, '--check')
        self.run_report(0, separate_process=True)
        original = self.output.read_text(encoding='utf-8')
        self.assertIn('-55 ms (-50.0%)', original)
        self.assertIn('E2E: persisted', original)
        self.run_report(0, '--check')
        (self.root / 'after.log').write_text('recovery: failed', encoding='utf-8')
        self.run_report(2, '--check', separate_process=True)
        self.assertEqual(self.output.read_text(encoding='utf-8'), original)

    def test_fewer_tests_require_replacement_evidence_and_all_observations(self):
        self.data['goal'] = 'simplify'
        self.data['after']['passed'] = 1
        (self.root / 'after.log').write_text('E2E: price, recovery: pass; elapsed ms: [60, 55, 50]', encoding='utf-8')
        self.run_report(1)
        self.data['reductions']['unit: price'] = 'E2E checks the same price and recovery'
        self.data['after']['coverage']['discount'] = 'E2E: price'
        self.run_report(0)
        self.assertIn('E2E checks the same price', self.output.read_text(encoding='utf-8'))
        del self.data['after']['coverage']['recovery']
        self.run_report(1)
        self.assertIn('recovery | E2E: persisted | 미확인', self.output.read_text(encoding='utf-8'))

    def test_interrupted_work_keeps_a_report_without_claiming_savings(self):
        for side in ('before', 'after'):
            with self.subTest(side=side):
                original, self.data[side] = self.data[side], None
                self.run_report(1)
                report = self.output.read_text(encoding='utf-8')
                self.assertIn('보류', report)
                self.assertIn('미측정', report)
                self.assertNotIn('시간 변화:', report)
                self.data[side] = original

    def test_fast_but_incomparable_or_unverified_runs_are_not_accepted(self):
        for change in [dict(wall_ms=[50]), dict(wall_ms=[]), dict(wall_ms=[110, 110, 110]),
                       dict(conditions='cold'), dict(evidence='before.log'), dict(passed=0),
                       dict(skipped=1), dict(failed=1)]:
            with self.subTest(change=change):
                original = self.data['after']
                self.data['after'] = original | change
                self.run_report(1)
                self.assertIn('보류', self.output.read_text(encoding='utf-8'))
                self.data['after'] = original

    def test_speed_cannot_be_claimed_for_another_build_or_a_shorter_command(self):
        self.data['reductions'] = {'discount': 'incorporated into checkout'}
        for change in [dict(base='checkout-v2'), dict(command='just test-price'), dict(passed=1)]:
            with self.subTest(change=change):
                original = self.data['after']
                self.data['after'] = original | change
                self.run_report(1)
                self.assertNotIn('시간 변화:', self.output.read_text(encoding='utf-8'))
                self.data['after'] = original
        del self.data['before']['base']
        self.run_report(1)

    def test_evidence_outside_the_comparison_directory_is_rejected(self):
        self.data['after']['evidence'] = str(REPORT)
        self.run_report(2)
        self.assertFalse(self.output.exists())

    def test_rejection_reports_slowdown_and_cannot_be_relabelled_by_editing_markdown(self):
        self.data['decision'] = 'revert'
        self.data['after']['wall_ms'] = [230, 220, 210]
        self.run_report(1)
        report = self.output.read_text(encoding='utf-8')
        self.assertIn('+110 ms (+100.0%)', report)
        self.output.write_text(report.replace('기각', '채택'), encoding='utf-8')
        self.run_report(2, '--check')

    def test_duplicate_obligation_ids_cannot_hide_a_missing_check(self):
        self.data['before']['coverage'][' recovery '] = 'E2E: different confirmation'
        self.run_report(2)

    def test_missing_or_empty_evidence_is_an_error(self):
        evidence = self.root / 'before.log'
        evidence.unlink()
        self.run_report(2)
        evidence.touch()
        self.run_report(2)


if __name__ == '__main__':
    unittest.main()
