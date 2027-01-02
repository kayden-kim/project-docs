# /// script
# requires-python = ">=3.11"
# ///
"""Verify dispatcher-owned boundaries and early exits against real work trees."""

from contextlib import chdir, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import sys
from unittest.mock import patch
import unittest

sys.dont_write_bytecode = True
import test_verification_maintenance as case
from evidence import read
from report import main


class MandateTest(unittest.TestCase):
    setUp = case.MaintenanceTest.setUp
    cli = case.MaintenanceTest.cli

    @property
    def journal(self):
        return self.project / '.work/verification-maintenance/night.json'

    @property
    def grant(self):
        return self.root / '.maintenance-grants/project/night.json'

    def status(self):
        with chdir(self.project), redirect_stdout(StringIO()) as result:
            self.assertEqual(main(['night', '--status', '--json']), 0)
        return json.loads(result.getvalue())

    def test_no_local_approval_replacement_and_no_new_command(self):
        self.cli('start', case.PLAN, expected=2)
        case.grant(self.project, 'night', case.PLAN, tests=['other.py'])
        self.cli('start', case.PLAN, expected=2)
        case.grant(self.project, 'night', case.PLAN)
        for change in (dict(scope='other'), dict(purpose='exercise'), dict(protected=[]),
                       dict(required_approvals={'release': 'approved by worker'}),
                       dict(permissions=dict(case.PLAN['permissions'], approval='different'))):
            self.cli('start', case.PLAN | change, expected=2)
        self.assertFalse(self.journal.exists())
        self.delegated = dict(reduce=False)
        self.cli('start', case.PLAN)
        self.cli('probe', dict(mode='first', suite='unit', command=[sys.executable, '-c', 'print(123)']), expected=1)
        self.cli('before', case.REDUCE, expected=1)
        self.assertFalse(read(self.journal)['changes'])
        self.assertFalse(list((self.out / 'raw').iterdir()))

    def test_revocation_after_finish_stops_final_adoption(self):
        self.cli('start', case.PLAN)
        self.cli('finish')
        data = self.grant.read_bytes()
        self.grant.unlink()
        self.assertEqual(self.status()['allowed'], ['--close'])
        self.cli('check', expected=2)
        self.grant.write_text(json.dumps(dict(json.loads(data), reduce=False)))
        self.cli('check', expected=2)
        self.assertFalse(read(self.journal)['complete'])
        self.assertFalse(list(self.journal.parent.glob('history/*/night.json')))
        self.grant.write_bytes(data)
        self.cli('check')

    def test_five_minutes_left_expiry_and_explicit_cumulative_extension(self):
        end = (datetime.now(timezone.utc) + timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
        self.delegated = dict(deadline=end.isoformat(), seconds=172800)
        self.cli('start', case.PLAN, extra=('--seconds', '172800', '--reserve', '30'))
        self.cli('stop')
        with patch('time.time', return_value=end.timestamp() - 300):
            self.cli('resume', extra=('--seconds', '301'), expected=2)
            self.cli('resume', extra=('--reserve', '0'), expected=2)
            self.cli('resume')
            self.assertEqual(self.status()['remaining_seconds'], 300)
            self.cli('stop')
            self.cli('resume')
            self.assertEqual(read(self.journal)['deadline'], end.timestamp())
        with patch('time.time', return_value=end.timestamp()):
            self.assertEqual(self.status()['allowed'], ['--close'])
            self.cli('resume', expected=2)
            extension = dict(deadline=(end + timedelta(hours=1)).isoformat(), seconds=172800, reason='owner #71')
            self.grant.write_text(json.dumps(dict(read(self.grant), extension=extension)))
            self.assertIn('--resume', self.status()['allowed'])
            self.cli('resume')
            self.assertEqual(self.status()['remaining_seconds'], 3600)
            self.assertEqual(read(self.journal)['original_deadline'], end.timestamp())

    def test_command_allowance_includes_prior_probes_and_final_gate(self):
        self.delegated = dict(max_commands=3)
        self.cli('start', case.PLAN)
        self.cli('probe', dict(mode='first', suite='unit'))
        self.cli('stop')
        self.cli('resume')
        self.cli('before', case.REDUCE, expected=1)
        self.assertEqual(read(self.journal)['sequence'], 1)
        self.cli('probe', dict(mode='suite', suite='unit'))
        self.assertNotIn('--probe', self.status()['allowed'])
        self.cli('probe', dict(mode='suite', suite='unit'), expected=1)
        self.cli('finish')
        self.cli('check')
        self.assertEqual(read(self.journal)['sequence'], 3)

    def test_impossible_and_unprofitable_experiments_stop_before_any_command(self):
        self.cli('start', case.PLAN)
        for cost in (dict(trial_ms=1000, final_ms=100, savings_ms=1000),
                     dict(trial_ms=1000, final_ms=10**9), dict(trial_ms=10**9, final_ms=1000)):
            self.cli('before', dict(case.REDUCE, estimate=dict(cost, evidence='build trace')), expected=1)
        self.assertFalse(list((self.out / 'raw').iterdir()))
        self.cli('before', case.REDUCE)
        original = self.journal.read_bytes(), self.change.read_bytes()
        for action in ('defer', 'reject'):
            for reason in ('', ' ', ' leading space', 'a\nb'):
                self.cli(action, reason, expected=2)
                self.assertEqual((self.journal.read_bytes(), self.change.read_bytes()), original)
        self.cli('reject', 'unique signal', expected=1)
        self.cli('before', dict(case.REDUCE, id='renamed'), expected=1)
        self.assertEqual(read(self.journal)['sequence'], 1)
        self.assertEqual(read(self.change)['decision'], 'revert')

    def test_one_shot_preserves_mandatory_suite_results_and_evidence(self):
        plan = {k: v for k, v in case.PLAN.items() if k != 'permissions'}
        gate = dict(kind='tests', format='junit', command=plan['suites']['unit']['command'], tests=['Cart.limit'])
        self.cli('observe', dict(plan, required=dict(release=gate)))
        state = read(self.journal)
        self.assertTrue(state['complete'])
        self.assertEqual(state['finals'][0]['shared'], {'release': 'unit'})
        raw = self.out / state['finals'][0]['runs'][0]['path'] / 'result'
        raw.write_text('<testsuite/>')
        self.cli('check', expected=2)
        self.cli('observe', dict(plan, purpose='exercise', required=dict(release=dict(gate, tests=['Cart.missing']))),
                 run='other', expected=1)
        self.assertIn('Cart.missing', read(self.out.parent / 'other/summary.json')['status'])

    def test_exercise_cannot_lower_operating_baseline_or_charge_observation(self):
        gate = dict(kind='tests', format='junit', tests=['Cart.limit'], command=case.PLAN['suites']['unit']['command'])
        self.cli('start', dict(case.PLAN, required=dict(release=gate)), run='production')
        self.cli('finish', run='production')
        self.cli('check', run='production')
        self.cli('start', dict(case.PLAN, purpose='exercise'), run='exercise')
        self.cli('finish', run='exercise')
        self.cli('check', run='exercise')
        self.cli('start', case.PLAN)
        status = self.status()
        self.assertNotIn('--before', status['allowed'])
        self.assertNotIn('--finish', status['allowed'])
        self.assertIn('--probe', status['allowed'])
        self.cli('before', case.REDUCE, expected=1)
        self.assertFalse(list((self.out / 'raw').iterdir()))
        self.assertIn('release', read(self.journal)['status'])
        self.assertEqual(read(self.journal)['summary']['condition_base'], 'production')

    def test_external_first_failure_survives_retry_and_scope_transfer(self):
        first = self.project / '.work/reports/night/first.xml'
        first.parent.mkdir(parents=True)
        xml = '<testsuite><testcase classname="Cart" name="limit">%s</testcase></testsuite>'
        first.write_text(xml % '<error message="network"/>')
        first.with_name('retry.xml').write_text(xml % '')
        self.delegated = dict(external=[dict(suite='unit', first='.work/reports/night/first.xml',
                                             retry='.work/reports/night/retry.xml')])
        self.cli('start', case.PLAN)
        self.cli('before', case.REDUCE, expected=1)
        self.cli('finish', expected=1)
        self.assertFalse(list((self.out / 'raw').iterdir()))
        self.cli('close', 'needs owner', expected=1)
        self.delegated = {}
        split = dict(case.PLAN, scope='settlement', scope_sources=['checkout'], scope_approval='split #5')
        self.cli('start', split, run='later')
        self.cli('finish', run='later', expected=1)
        self.assertIn('Cart.limit', read(self.out.parent / 'later/summary.json')['status'])


if __name__ == '__main__':
    unittest.main()
